import { describe, expect, it } from "vitest";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const sourcePath = new URL("./background.js", import.meta.url);
const source = await readFile(sourcePath, "utf8");

function loadApi() {
  const intervals = [];
  const timeouts = [];
  const context = {
    __FARSIDE_TABS_EXTENSION_TEST__: true,
    TextEncoder,
    URL,
    setTimeout(callback, delay) {
      timeouts.push({ callback, delay });
      return timeouts.length;
    },
    clearTimeout() {},
    setInterval(callback, delay) {
      intervals.push({ callback, delay });
      return intervals.length;
    },
  };
  context.globalThis = context;
  vm.runInNewContext(source, context, { filename: sourcePath.pathname });
  return { api: context.__FARSIDE_TABS_EXTENSION_API__, intervals, timeouts };
}

function tab(id, overrides = {}) {
  return {
    id,
    windowId: 1,
    index: id - 1,
    active: id === 1,
    title: `Tab ${id}`,
    url: "https://example.test/",
    ...overrides,
  };
}

describe("Farside tabs background", () => {
  it("normalizes hostile URLs and bounds tab metadata", () => {
    const { api } = loadApi();
    const normalized = api.normalizeTab(
      tab(1, {
        title: "é".repeat(300),
        url: "file:///private/secret",
      }),
    );
    expect(normalized.url).toBe("about:blank");
    expect(api.normalizeTab(tab(2, { url: "https://@example.test/" })).url).toBe("about:blank");
    expect(api.normalizeTab(tab(3, { url: "http://127.0.0.1/" })).url).toBe("about:blank");
    expect(api.normalizeTab(tab(4, { url: "http://[::1]/" })).url).toBe("about:blank");
    expect(new TextEncoder().encode(normalized.title).byteLength).toBeLessThanOrEqual(
      api.MAX_TITLE_BYTES,
    );
    expect(api.normalizeTab(tab(0))).toBeNull();
    expect(api.normalizeTab(tab(2, { id: 2, windowId: 0 }))).toBeNull();
    for (const address of ["100.64.0.1", "192.0.2.1", "198.18.0.1", "198.51.100.1", "203.0.113.1", "[2002::1]"]) {
      expect(api.safeUrl(`https://${address}/`)).toBe("about:blank");
    }
  });

  it("clips snapshots to the tab and message bounds", () => {
    const { api } = loadApi();
    const snapshot = api.buildSnapshot(
      Array.from({ length: api.MAX_TABS + 10 }, (_, index) =>
        tab(index + 1, {
          active: index === 0,
          title: "t".repeat(api.MAX_TITLE_BYTES),
          url: "https://example.test/" + "u".repeat(api.MAX_URL_BYTES - 22),
        }),
      ),
    );
    expect(snapshot.type).toBe("snapshot");
    expect(snapshot.tabs).toHaveLength(api.MAX_TABS);
    expect(api.encodedSnapshotSize(snapshot)).toBeLessThanOrEqual(api.MAX_MESSAGE_BYTES);
  });

  it("uses tabs query and native messaging without browser actions", async () => {
    const { api } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    const port = {
      onDisconnect: listeners(),
      postMessage(message) {
        sent.push(message);
      },
    };
    const browserApi = {
      tabs: {
        query: async () => [tab(1)],
        onCreated: listeners(),
        onUpdated: listeners(),
        onRemoved: listeners(),
        onMoved: listeners(),
        onActivated: listeners(),
        onAttached: listeners(),
        onDetached: listeners(),
      },
      runtime: {
        connectNative: () => port,
        onStartup: listeners(),
        onInstalled: listeners(),
      },
    };
    const sender = api.createSnapshotSender(browserApi);
    sender.schedule();
    await sender.send();
    expect(sent).toHaveLength(1);
    expect(sent[0]).toEqual({
      type: "snapshot",
      tabs: [tab(1)],
      history: [], bookmarks: [], historySupported: false, bookmarksSupported: false,
      historyFresh: false, bookmarksFresh: false, libraryFresh: false,
    });
  });

  it("reads bounded Firefox history and bookmarks and redacts unsafe destinations", async () => {
    const { api } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    let historyQuery;
    const browserApi = {
      tabs: { query: async () => [tab(1)], onCreated: listeners(), onUpdated: listeners(), onRemoved: listeners(),
        onMoved: listeners(), onActivated: listeners(), onAttached: listeners(), onDetached: listeners() },
      history: { search: async (query) => {
        historyQuery = query;
        return [
        { title: "Recent", url: "https://example.org/", lastVisitTime: 1234 },
        { title: "Local", url: "http://127.0.0.1/", lastVisitTime: 1235 },
        ];
      } },
      bookmarks: { getRecent: async (limit) => {
        expect(limit).toBe(api.MAX_BOOKMARKS);
        return [
          { title: "Saved", url: "https://example.net/" },
          { title: "Private host", url: "http://192.168.1.2/" },
          { title: "Nested", url: "https://example.com/" },
        ];
      } },
      runtime: { connectNative: () => ({ onDisconnect: listeners(), postMessage: (message) => sent.push(message) }),
        onStartup: listeners(), onInstalled: listeners() },
    };
    const sender = api.createSnapshotSender(browserApi);
    await sender.refreshLibrary(true);
    sender.schedule();
    await sender.send();
    expect(sent[0].history).toEqual([{ title: "Recent", url: "https://example.org/", lastVisitTime: 1234 }]);
    expect(historyQuery).toEqual({ text: "", startTime: 0, maxResults: api.MAX_HISTORY });
    expect(sent[0].bookmarks.map((entry) => entry.title)).toEqual(["Saved", "Nested"]);
    expect(sent[0].historySupported).toBe(true);
    expect(sent[0].bookmarksSupported).toBe(true);
    expect(sent[0].historyFresh).toBe(true);
    expect(sent[0].bookmarksFresh).toBe(true);
    expect(sent[0].libraryFresh).toBe(true);
  });

  it("never converts an untitled or URL-titled library record into visible URL text", async () => {
    const { api } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    const browserApi = {
      tabs: { query: async () => [tab(1)] },
      history: { search: async () => [
        { title: "", url: "https://example.org/reset?token=history-secret#account", lastVisitTime: 1234 },
        { title: "https://example.org/login?token=title-secret", url: "https://example.org/login?token=title-secret", lastVisitTime: 1235 },
      ] },
      bookmarks: { getRecent: async () => [
        { title: "", url: "https://example.net/recover?token=bookmark-secret#account" },
      ] },
      runtime: { connectNative: () => ({ onDisconnect: listeners(), postMessage: (message) => sent.push(message) }) },
    };

    const sender = api.createSnapshotSender(browserApi);
    await sender.refreshLibrary(true);
    sender.schedule();
    await sender.send();
    expect(sent[0].tabs).toHaveLength(1);
    expect(sent[0].history.map((entry) => entry.title)).toEqual(["Untitled page", "Untitled page"]);
    expect(sent[0].bookmarks[0].title).toBe("Untitled page");
    expect(sent[0].history.map((entry) => entry.title).join(" ")).not.toContain("history-secret");
    expect(sent[0].history.map((entry) => entry.title).join(" ")).not.toContain("title-secret");
    expect(sent[0].bookmarks[0].title).not.toContain("bookmark-secret");
    expect(sent[0].history[0].url).toContain("history-secret");
  });

  it("does not call an unbounded bookmarks API or claim unsupported libraries are current", async () => {
    const { api } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    const browserApi = { tabs: { query: async () => [tab(1)], onCreated: listeners(), onUpdated: listeners(), onRemoved: listeners(), onMoved: listeners(), onActivated: listeners(), onAttached: listeners(), onDetached: listeners() },
      runtime: { connectNative: () => ({ onDisconnect: listeners(), postMessage: (message) => sent.push(message) }), onStartup: listeners(), onInstalled: listeners() } };
    const sender = api.createSnapshotSender(browserApi);
    sender.schedule();
    await sender.send();
    expect(sent[0].libraryFresh).toBe(false);
    expect(sent[0].bookmarksSupported).toBe(false);
  });

  it("publishes live tabs while a Firefox library API is still pending", async () => {
    const { api } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    const browserApi = {
      tabs: { query: async () => [tab(1)], onCreated: listeners(), onUpdated: listeners(), onRemoved: listeners(), onMoved: listeners(), onActivated: listeners(), onAttached: listeners(), onDetached: listeners() },
      history: { search: () => new Promise(() => {}) },
      bookmarks: { getRecent: async () => [] },
      runtime: { connectNative: () => ({ onDisconnect: listeners(), postMessage: (message) => sent.push(message) }), onStartup: listeners(), onInstalled: listeners() },
    };
    const sender = api.createSnapshotSender(browserApi);
    sender.schedule();
    await sender.send();
    expect(sent).toHaveLength(1);
    expect(sent[0].tabs).toEqual([tab(1)]);
    expect(sent[0].historyFresh).toBe(false);
  });

  it("bounds hostile titles in one pass without splitting Unicode code points", () => {
    const { api } = loadApi();
    const title = api.boundedText(`${"x".repeat(1000000)}😀`, api.MAX_TITLE_BYTES);
    expect(title).toBe("x".repeat(api.MAX_TITLE_BYTES));
    const emojiFirst = api.boundedText(`😀${"x".repeat(1000)}`, 3);
    expect(emojiFirst).toBe("");
    expect(api.boundedText("\uD800", api.MAX_TITLE_BYTES)).toBe("\uFFFD");
  });

  it("refreshes unchanged tab state on a two-second heartbeat", async () => {
    const { api, intervals } = loadApi();
    const listeners = () => ({ addListener() {} });
    const sent = [];
    const port = { onDisconnect: listeners(), postMessage: (message) => sent.push(message) };
    const browserApi = {
      tabs: {
        query: async () => [tab(1)],
        onCreated: listeners(), onUpdated: listeners(), onRemoved: listeners(),
        onMoved: listeners(), onActivated: listeners(), onAttached: listeners(), onDetached: listeners(),
      },
      runtime: { connectNative: () => port, onStartup: listeners(), onInstalled: listeners() },
    };
    const sender = api.install(browserApi);
    await sender.send();
    intervals[0].callback();
    await sender.send();
    expect(intervals[0].delay).toBe(2000);
    expect(sent).toHaveLength(2);
  });

  it("keeps manifest permissions and source surface narrow", async () => {
    const manifest = JSON.parse(await readFile(new URL("./manifest.json", import.meta.url), "utf8"));
    expect(manifest.permissions).toEqual(["tabs", "history", "bookmarks", "nativeMessaging"]);
    expect(manifest.content_scripts).toBeUndefined();
    expect(source).not.toMatch(/https?:\/\//);
  });
});
