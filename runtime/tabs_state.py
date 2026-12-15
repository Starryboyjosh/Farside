"""Private, read-only Firefox tab and library snapshot channel for the active lease."""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import stat
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

MAX_TAB_STATE_BYTES = 180_000
MAX_TABS = 128
MAX_HISTORY = 30
MAX_BOOKMARKS = 50
MAX_TITLE_BYTES = 256
MAX_URL_BYTES = 1024
TAB_STATE_FRESH_SECONDS = 5.0
SOCKET_RELATIVE_PATH = Path(".fs") / "t"
UNIX_PATH_LIMIT = 108
ALLOWED_ABOUT_PAGES = {
    "about:blank", "about:home", "about:newtab", "about:downloads",
    "about:preferences", "about:privatebrowsing",
}


def _positive_integer(value: Any, maximum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= maximum


def _valid_url(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        if len(value.encode("utf-8")) > MAX_URL_BYTES:
            return False
    except UnicodeEncodeError:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    if value in ALLOWED_ABOUT_PAGES:
        return True
    try:
        parsed = urlsplit(value)
        # Accessing port validates malformed port syntax as well.
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    hostname = parsed.hostname.rstrip(".").casefold()
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    return ip is None or ip.is_global


def _library_entries(value: Any, *, history: bool) -> list[dict[str, Any]]:
    limit = MAX_HISTORY if history else MAX_BOOKMARKS
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("Firefox library snapshot exceeds its item limit")
    result: list[dict[str, Any]] = []
    for item in value:
        expected = {"title", "url", "lastVisitTime"} if history else {"title", "url"}
        if not isinstance(item, dict) or set(item) != expected:
            raise ValueError("invalid Firefox library record")
        title, url = item["title"], item["url"]
        if not isinstance(title, str) or len(title.encode("utf-8")) > MAX_TITLE_BYTES:
            raise ValueError("Firefox library title is invalid")
        if not isinstance(url, str):
            raise ValueError("Firefox library URL is invalid")
        if not _valid_url(url):
            # Drop one unsupported saved destination without losing live tabs.
            continue
        entry = {"title": title, "url": url}
        if history:
            visited = item["lastVisitTime"]
            if type(visited) is not int or visited < 0 or visited > 2**53 - 1:
                raise ValueError("Firefox history timestamp is invalid")
            entry["lastVisitTime"] = visited
        result.append(entry)
    return result


def validate_tab_snapshot(message: Any) -> dict[str, Any]:
    """Validate and minimize one native-host snapshot before it reaches the API."""
    expected_keys = {"type", "tabs", "history", "bookmarks", "historySupported", "bookmarksSupported",
        "historyFresh", "bookmarksFresh", "libraryFresh"}
    if not isinstance(message, dict) or set(message) != expected_keys or message.get("type") != "snapshot":
        raise ValueError("invalid tab snapshot envelope")
    source_tabs = message.get("tabs")
    if not isinstance(source_tabs, list) or len(source_tabs) > MAX_TABS:
        raise ValueError("tab snapshot exceeds the tab limit")

    tabs: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    active_by_window: set[int] = set()
    for item in source_tabs:
        if not isinstance(item, dict) or set(item) != {"id", "windowId", "index", "active", "title", "url"}:
            raise ValueError("invalid tab record")
        tab_id, window_id, index = item["id"], item["windowId"], item["index"]
        active = item["active"]
        title, url = item["title"], item["url"]
        if not _positive_integer(tab_id, 2**53 - 1) or tab_id in seen_ids:
            raise ValueError("tab ID is invalid or duplicated")
        if not _positive_integer(window_id, 2**31 - 1):
            raise ValueError("tab window ID is invalid")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < MAX_TABS:
            raise ValueError("tab index is invalid")
        if not isinstance(active, bool):
            raise ValueError("tab active state is invalid")
        if not isinstance(title, str):
            raise ValueError("tab title is invalid")
        try:
            title_length = len(title.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise ValueError("tab title is not valid Unicode") from exc
        if title_length > MAX_TITLE_BYTES:
            raise ValueError("tab title exceeds its size limit")
        if not isinstance(url, str) or not url:
            raise ValueError("tab URL is invalid")
        try:
            if len(url.encode("utf-8")) > MAX_URL_BYTES:
                raise ValueError("tab URL exceeds its size limit")
        except UnicodeEncodeError as exc:
            raise ValueError("tab URL is not valid Unicode") from exc
        if active and window_id in active_by_window:
            raise ValueError("a window cannot have multiple active tabs")
        seen_ids.add(tab_id)
        if active:
            active_by_window.add(window_id)
        tabs.append({
            "id": tab_id,
            "windowId": window_id,
            "index": index,
            "active": active,
            "title": title,
            # Redact per-tab. A private, malformed or otherwise unsupported
            # destination must not discard the whole live tab snapshot.
            "url": url if _valid_url(url) else "about:blank",
        })

    history = _library_entries(message["history"], history=True)
    bookmarks = _library_entries(message["bookmarks"], history=False)
    for key in ("historySupported", "bookmarksSupported", "historyFresh", "bookmarksFresh", "libraryFresh"):
        if type(message[key]) is not bool:
            raise ValueError("Firefox library availability is invalid")
    expected_library_fresh = (message["historySupported"] or message["bookmarksSupported"]) and \
        (not message["historySupported"] or message["historyFresh"]) and \
        (not message["bookmarksSupported"] or message["bookmarksFresh"])
    if message["libraryFresh"] != expected_library_fresh:
        raise ValueError("Firefox library freshness is inconsistent")
    wire = json.dumps({"type": "snapshot", "tabs": tabs, "history": history, "bookmarks": bookmarks,
        "historySupported": message["historySupported"], "bookmarksSupported": message["bookmarksSupported"],
        "historyFresh": message["historyFresh"], "bookmarksFresh": message["bookmarksFresh"],
        "libraryFresh": message["libraryFresh"]}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(wire) > MAX_TAB_STATE_BYTES:
        raise ValueError("Firefox state snapshot exceeds its message limit")
    return {"tabs": tabs, "history": history, "bookmarks": bookmarks,
        "historySupported": message["historySupported"], "bookmarksSupported": message["bookmarksSupported"],
        "historyFresh": message["historyFresh"], "bookmarksFresh": message["bookmarksFresh"],
        "libraryFresh": message["libraryFresh"]}


class TabStateBridge:
    """Accept bounded tab snapshots from only the unprivileged Firefox UID."""

    def __init__(self, profile: Path, session_id: str, *, browser_uid: int, browser_gid: int):
        self.profile = profile
        self.session_id = session_id
        self.browser_uid = browser_uid
        self.browser_gid = browser_gid
        self.socket_path = profile / SOCKET_RELATIVE_PATH
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._inode: tuple[int, int] | None = None
        self._snapshot_lock = threading.Lock()
        self._tabs: list[dict[str, Any]] | None = None
        self._library: dict[str, Any] | None = None
        self._observed_monotonic: float | None = None
        self._observed_wall: float | None = None

    def start(self) -> None:
        state_dir = self.socket_path.parent
        if self.profile.is_symlink() or not self.profile.is_dir():
            raise RuntimeError("Firefox profile directory is unsafe")
        if state_dir.is_symlink():
            raise RuntimeError("tab state directory cannot be a symbolic link")
        encoded_path = os.fsencode(self.socket_path)
        if len(encoded_path) >= UNIX_PATH_LIMIT:
            raise RuntimeError("tab state socket path exceeds the Unix socket limit")
        state_dir.mkdir(mode=0o750, exist_ok=True)
        if not state_dir.is_dir():
            raise RuntimeError("tab state path is not a directory")
        if os.geteuid() == 0:
            os.chown(state_dir, 0, self.browser_gid)
        os.chmod(state_dir, 0o750)

        try:
            existing = self.socket_path.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if not stat.S_ISSOCK(existing.st_mode):
                raise RuntimeError("refusing to replace a non-socket tab state path")
            self.socket_path.unlink()

        endpoint = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            endpoint.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            endpoint.settimeout(0.25)
            endpoint.bind(str(self.socket_path))
            if os.geteuid() == 0:
                os.chown(self.socket_path, 0, self.browser_gid)
            os.chmod(self.socket_path, 0o660)
            metadata = self.socket_path.lstat()
            self._inode = (metadata.st_dev, metadata.st_ino)
            self._socket = endpoint
        except Exception:
            endpoint.close()
            self.socket_path.unlink(missing_ok=True)
            raise

        self._thread = threading.Thread(target=self._serve, name="farside-tab-state", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        endpoint = self._socket
        if endpoint is None:
            return
        credential_size = struct.calcsize("3i")
        while not self._stopping.is_set():
            try:
                payload, ancillary, flags, _address = endpoint.recvmsg(
                    MAX_TAB_STATE_BYTES + 1, socket.CMSG_SPACE(credential_size)
                )
            except TimeoutError:
                if self._stopping.is_set():
                    return
                continue
            except OSError:
                if self._stopping.is_set():
                    return
                continue
            if flags & getattr(socket, "MSG_TRUNC", 0):
                continue
            if len(payload) > MAX_TAB_STATE_BYTES:
                continue
            peer_uid = None
            for level, kind, data in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and len(data) >= credential_size:
                    _pid, peer_uid, _gid = struct.unpack("3i", data[:credential_size])
                    break
            if peer_uid != self.browser_uid:
                continue
            try:
                message = json.loads(payload)
                snapshot = validate_tab_snapshot(message)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
                continue
            received_mono = time.monotonic()
            received_wall = time.time()
            with self._snapshot_lock:
                self._tabs = snapshot["tabs"]
                self._library = {key: snapshot[key] for key in ("history", "bookmarks", "historySupported", "bookmarksSupported",
                    "historyFresh", "bookmarksFresh", "libraryFresh")}
                self._observed_monotonic = received_mono
                self._observed_wall = received_wall

    def state(self) -> dict[str, Any]:
        with self._snapshot_lock:
            if self._tabs is None or self._observed_monotonic is None or self._observed_wall is None:
                return {"tabs": [], "fresh": False, "observedAt": None, "history": [], "bookmarks": [],
                    "historySupported": False, "bookmarksSupported": False, "historyFresh": False,
                    "bookmarksFresh": False, "libraryFresh": False}
            return {
                "tabs": list(self._tabs),
                "fresh": time.monotonic() - self._observed_monotonic <= TAB_STATE_FRESH_SECONDS,
                "observedAt": self._observed_wall,
                **(self._library or {}),
            }

    def close(self) -> None:
        self._stopping.set()
        endpoint = self._socket
        if endpoint is not None:
            if self._thread is not None:
                self._thread.join(timeout=1)
            endpoint.close()
            self._socket = None
        try:
            metadata = self.socket_path.lstat()
            if self._inode == (metadata.st_dev, metadata.st_ino) and stat.S_ISSOCK(metadata.st_mode):
                self.socket_path.unlink()
        except FileNotFoundError:
            pass
        with self._snapshot_lock:
            self._tabs = None
            self._library = None
            self._observed_monotonic = None
            self._observed_wall = None

    def __enter__(self) -> "TabStateBridge":
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
