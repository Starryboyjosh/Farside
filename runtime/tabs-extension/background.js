"use strict";

// Keep these bounds in sync with host.py.  They bound both browser data read
// and the largest datagram the worker will accept.
const NATIVE_HOST_NAME = "farside_tabs";
const MAX_TABS = 128;
const MAX_HISTORY = 30;
const MAX_BOOKMARKS = 50;
const MAX_TAB_ID = 2 ** 53 - 1;
const MAX_WINDOW_ID = 2 ** 31 - 1;
const MAX_TITLE_BYTES = 256;
const MAX_URL_BYTES = 1024;
// Leave one byte for the native host's newline when it forwards the frame as
// a Unix datagram capped at 180,000 bytes.
const MAX_MESSAGE_BYTES = 179999;
const SNAPSHOT_DEBOUNCE_MS = 100;
const SNAPSHOT_REFRESH_MS = 2000;
const LIBRARY_REFRESH_MS = 30000;

const textEncoder = new TextEncoder();

function utf8Length(value) {
  return textEncoder.encode(value).byteLength;
}

function boundedText(value, maxBytes) {
  if (typeof value !== "string") return "";
  // One pass keeps hostile, very long document titles cheap to process and
  // appends only complete Unicode code points.
  let result = "";
  let bytes = 0;
  for (const character of value) {
    const codePoint = character.codePointAt(0);
    const safeCharacter = codePoint >= 0xd800 && codePoint <= 0xdfff ? "\uFFFD" :
      codePoint <= 0x1f || codePoint === 0x7f ? " " : character;
    const characterBytes = utf8Length(safeCharacter);
    if (bytes + characterBytes > maxBytes) break;
    result += safeCharacter;
    bytes += characterBytes;
  }
  return result;
}

function isNonGlobalHost(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  if (host === "localhost" || host.endsWith(".localhost") || host.endsWith(".local") || host.endsWith(".internal")) {
    return true;
  }
  if (host.includes(":")) {
    const address = host.startsWith("[") && host.endsWith("]") ? host.slice(1, -1) : host;
    const firstHextet = Number.parseInt(address.split(":", 1)[0] || "0", 16);
    const normalized = address.toLowerCase();
    return !Number.isFinite(firstHextet) || firstHextet < 0x2000 || firstHextet > 0x3fff ||
      normalized.startsWith("2001:db8:") || normalized.startsWith("2002:");
  }
  const octets = host.split(".");
  if (octets.length !== 4 || octets.some((part) => !/^\d+$/.test(part))) return false;
  const values = octets.map(Number);
  if (values.some((value) => value > 255)) return true;
  const [first, second, third] = values;
  if ((first === 100 && second >= 64 && second <= 127) ||
      (first === 192 && second === 0 && third === 2) ||
      (first === 192 && second === 88 && third === 99) ||
      (first === 198 && (second === 18 || second === 19)) ||
      (first === 198 && second === 51 && third === 100) ||
      (first === 203 && second === 0 && third === 113)) return true;
  return values[0] === 0 || values[0] === 10 || values[0] === 127 ||
    (first === 169 && second === 254) ||
    (first === 172 && second >= 16 && second <= 31) ||
    (first === 192 && (second === 168 || (second === 0 && third === 0))) || first >= 224;
}

function safeUrl(value) {
  if (value === "about:blank") return value;
  if (typeof value !== "string") return "about:blank";
  if (utf8Length(value) > MAX_URL_BYTES || [...value].some((character) => {
    const codePoint = character.codePointAt(0);
    return codePoint <= 0x1f || codePoint === 0x7f;
  })) {
    return "about:blank";
  }
  const authorityStart = value.indexOf("://");
  const authorityTail = authorityStart < 0 ? "" : value.slice(authorityStart + 3);
  const authorityOffset = authorityTail.search(/[/?#]/);
  const authorityEnd = authorityOffset < 0 ? value.length : authorityStart + 3 + authorityOffset;
  const authority = value.slice(authorityStart + 3, authorityEnd);
  if (authority.includes("@")) return "about:blank";
  try {
    const parsed = new URL(value);
    const scheme = parsed.protocol.toLowerCase();
    if (scheme !== "http:" && scheme !== "https:") return "about:blank";
    if (parsed.username || parsed.password || !parsed.hostname || isNonGlobalHost(parsed.hostname)) {
      return "about:blank";
    }
    // Firefox can expose a URL with a valid scheme but an invalid port through
    // an opaque value.  Accessing port validates it in URL implementations.
    void parsed.port;
    return value;
  } catch {
    return "about:blank";
  }
}

function normalizeTab(tab) {
  if (!tab || !Number.isSafeInteger(tab.id) || tab.id <= 0 || tab.id > MAX_TAB_ID) return null;
  if (!Number.isSafeInteger(tab.windowId) || tab.windowId <= 0 || tab.windowId > MAX_WINDOW_ID) return null;
  if (!Number.isSafeInteger(tab.index) || tab.index < 0 || tab.index >= MAX_TABS) return null;
  if (typeof tab.active !== "boolean") return null;
  return {
    id: tab.id,
    windowId: tab.windowId,
    index: tab.index,
    active: tab.active,
    title: boundedText(tab.title, MAX_TITLE_BYTES),
    url: safeUrl(tab.url),
  };
}

function normalizeLibraryEntry(entry, includeDate = false) {
  if (!entry || typeof entry !== "object") return null;
  const url = safeUrl(entry.url);
  if (url === "about:blank") return null;
  const title = boundedText(entry.title, MAX_TITLE_BYTES);
  // Firefox may return an empty title for redirects, downloads, or pages that
  // have not finished loading. Never turn the URL into display text: query
  // strings and fragments can contain credentials or recovery tokens.
  const normalized = { title: title && title !== entry.url ? title : "Untitled page", url };
  if (includeDate) normalized.lastVisitTime = Number.isFinite(entry.lastVisitTime) && entry.lastVisitTime > 0
    ? Math.trunc(entry.lastVisitTime) : 0;
  return normalized;
}

function buildSnapshot(tabs, library = {}) {
  if (!Array.isArray(tabs)) tabs = [];
  const normalized = [];
  const seenIds = new Set();
  for (const tab of tabs) {
    if (normalized.length >= MAX_TABS) break;
    const candidate = normalizeTab(tab);
    if (!candidate || seenIds.has(candidate.id)) continue;
    seenIds.add(candidate.id);
    normalized.push(candidate);
  }
  const snapshot = {
    type: "snapshot",
    tabs: normalized,
    history: Array.isArray(library.history) ? library.history.slice(0, MAX_HISTORY).map((item) => normalizeLibraryEntry(item, true)).filter(Boolean) : [],
    bookmarks: Array.isArray(library.bookmarks) ? library.bookmarks.slice(0, MAX_BOOKMARKS).map((item) => normalizeLibraryEntry(item)).filter(Boolean) : [],
    historySupported: library.historySupported === true,
    bookmarksSupported: library.bookmarksSupported === true,
    historyFresh: library.historyFresh === true,
    bookmarksFresh: library.bookmarksFresh === true,
    libraryFresh: library.libraryFresh === true,
  };
  // With the current per-field bounds a normal Firefox tab set fits.  Keep a
  // defensive tail trim so a future metadata field cannot create an oversized
  // native-messaging frame.
  // The host appends one line-feed byte to each datagram.
  while (normalized.length && encodedSnapshotSize(snapshot) >= MAX_MESSAGE_BYTES) {
    normalized.pop();
  }
  return snapshot;
}

function encodedSnapshotSize(snapshot) {
  return utf8Length(JSON.stringify(snapshot));
}

function withTimeout(promise, timeoutMs) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Firefox library read timed out")), timeoutMs);
    Promise.resolve(promise).then(
      (value) => { clearTimeout(timer); resolve(value); },
      (error) => { clearTimeout(timer); reject(error); },
    );
  });
}

function createSnapshotSender(browserApi) {
  let port = null;
  let timer = null;
  let sending = false;
  let pending = false;
  let library = { history: [], bookmarks: [], historySupported: false, bookmarksSupported: false,
    historyFresh: false, bookmarksFresh: false, libraryFresh: false };
  let libraryUpdatedAt = 0;
  let libraryRefreshing = false;

  async function refreshLibrary(force = false) {
    if (libraryRefreshing || (!force && Date.now() - libraryUpdatedAt < LIBRARY_REFRESH_MS)) return;
    libraryRefreshing = true;
    libraryUpdatedAt = Date.now();
    const historySupported = Boolean(browserApi.history && typeof browserApi.history.search === "function");
    const bookmarksSupported = Boolean(browserApi.bookmarks && typeof browserApi.bookmarks.getRecent === "function");
    const [historyResult, bookmarkResult] = await Promise.all([
      (async () => {
        if (!historySupported) return { ok: false, records: [] };
        try {
          const records = await withTimeout(browserApi.history.search({ text: "", startTime: 0, maxResults: MAX_HISTORY }), 3000);
          return Array.isArray(records) ? { ok: true, records: records.slice(0, MAX_HISTORY).map((entry) => ({
            ...entry, title: entry.title,
          })) } : { ok: false, records: [] };
        } catch { return { ok: false, records: [] }; }
      })(),
      (async () => {
        if (!bookmarksSupported) return { ok: false, records: [] };
        try {
          // getRecent is bounded by Firefox itself, unlike getTree which would
          // materialize the user's complete bookmark database before truncation.
          const records = await withTimeout(browserApi.bookmarks.getRecent(MAX_BOOKMARKS), 3000);
          return Array.isArray(records) ? { ok: true, records: records.slice(0, MAX_BOOKMARKS).filter((entry) => typeof entry.url === "string") } : { ok: false, records: [] };
        } catch { return { ok: false, records: [] }; }
      })(),
    ]);
    const historyOk = historySupported && historyResult.ok;
    const bookmarksOk = bookmarksSupported && bookmarkResult.ok;
    library = {
      history: historyOk ? historyResult.records : library.history,
      bookmarks: bookmarksOk ? bookmarkResult.records : library.bookmarks,
      historySupported,
      bookmarksSupported,
      historyFresh: historyOk,
      bookmarksFresh: bookmarksOk,
      libraryFresh: (historySupported || bookmarksSupported) &&
        historyOk === historySupported && bookmarksOk === bookmarksSupported,
    };
    libraryRefreshing = false;
    schedule();
  }

  function schedule() {
    pending = true;
    if (timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      void send();
    }, SNAPSHOT_DEBOUNCE_MS);
  }

  function connect() {
    if (port) return port;
    try {
      const nextPort = browserApi.runtime.connectNative(NATIVE_HOST_NAME);
      nextPort.onDisconnect.addListener(() => {
        if (port === nextPort) port = null;
        schedule();
      });
      port = nextPort;
      return nextPort;
    } catch {
      port = null;
      return null;
    }
  }

  async function send() {
    if (sending || !pending) return;
    sending = true;
    pending = false;
    try {
      // Tab publishing is the readiness signal; library API latency must not
      // delay startup or suppress the two-second tab heartbeat.
      void refreshLibrary();
      const tabs = await browserApi.tabs.query({});
      const snapshot = buildSnapshot(tabs, library);
      if (encodedSnapshotSize(snapshot) > MAX_MESSAGE_BYTES) {
        // This should be unreachable with the per-field bounds above, but do
        // not hand an oversized frame to Firefox if an implementation changes.
        pending = true;
        return;
      }
      const activePort = connect();
      if (activePort) {
        try {
          activePort.postMessage(snapshot);
        } catch {
          if (port === activePort) port = null;
          pending = true;
        }
      } else {
        pending = true;
      }
    } catch {
      pending = true;
    } finally {
      sending = false;
      if (pending) schedule();
    }
  }

  return { schedule, send, buildSnapshot, refreshLibrary };
}

function install(browserApi) {
  const sender = createSnapshotSender(browserApi);
  const events = [
    browserApi.tabs.onCreated,
    browserApi.tabs.onUpdated,
    browserApi.tabs.onRemoved,
    browserApi.tabs.onMoved,
    browserApi.tabs.onActivated,
    browserApi.tabs.onAttached,
    browserApi.tabs.onDetached,
  ];
  for (const event of events) event.addListener(sender.schedule);
  if (browserApi.runtime.onStartup) browserApi.runtime.onStartup.addListener(sender.schedule);
  if (browserApi.runtime.onInstalled) browserApi.runtime.onInstalled.addListener(sender.schedule);
  // Firefox keeps this MV2 background alive. Refreshing periodically prevents
  // an unchanged tab set from expiring in the worker's freshness window.
  setInterval(sender.schedule, SNAPSHOT_REFRESH_MS);
  sender.schedule();
  return sender;
}

// MV2 background scripts run as ordinary browser scripts.  The test export is
// guarded so it cannot install or expose anything in a real Firefox profile.
if (typeof globalThis !== "undefined" && globalThis.__FARSIDE_TABS_EXTENSION_TEST__) {
  globalThis.__FARSIDE_TABS_EXTENSION_API__ = {
    boundedText,
    safeUrl,
    isNonGlobalHost,
    normalizeTab,
    buildSnapshot,
    encodedSnapshotSize,
    createSnapshotSender,
    install,
    MAX_TABS,
    MAX_HISTORY,
    MAX_BOOKMARKS,
    MAX_TAB_ID,
    MAX_WINDOW_ID,
    MAX_TITLE_BYTES,
    MAX_URL_BYTES,
    MAX_MESSAGE_BYTES,
  };
} else {
  install(browser);
}
