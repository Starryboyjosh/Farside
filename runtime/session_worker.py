#!/usr/bin/env python3
"""Root-owned, narrow local controller for the single Firefox lease."""

from __future__ import annotations

import json
import ipaddress
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from profile_store import ProfileStoreError, verify_profile_store
from probe_contract import READINESS_TIMEOUT_SECONDS, WORKER_HEALTH_SOCKET_SUFFIX
from tabs_state import TabStateBridge
from ublock_readiness import UBlockReadinessProbe
from firefox_sandbox import apply_firefox_filesystem_sandbox

SESSION_RE = re.compile(r"^[a-f0-9]{32}$")
USER_RE = re.compile(r"^[a-f0-9]{64}$")
STREAM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
CONTAINER_GENERATION_RE = re.compile(r"^[a-f0-9]{32}$")
MAX_MESSAGE = 4096
TAB_EXTENSION_READY_TIMEOUT_SECONDS = 15.0
UBLOCK_ADDON_ID = "uBlock0@raymondhill.net"
UBLOCK_FILTER_CACHE_MIN_BYTES = 512 * 1024
UBLOCK_FILTER_CACHE_FILE_LIMIT = 2 * 1024 * 1024
UBLOCK_FILTER_CACHE_SCAN_LIMIT = 4 * 1024 * 1024
UBLOCK_FILTER_CACHE_ENTRY_LIMIT = 512
UBLOCK_FILTER_CACHE_SCAN_TIMEOUT = 1.0
UBLOCK_METADATA_FILE_LIMIT = 1024 * 1024


class WorkerError(Exception):
    pass


class UnsafeProcessIdentityError(WorkerError):
    """Process cleanup cannot safely target the persisted browser identity."""


def _open_directory_chain(path: Path) -> int:
    """Open an absolute directory without following any replaced path component."""
    absolute = path.absolute()
    if ".." in absolute.parts:
        raise OSError("parent traversal is not allowed")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for component in absolute.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _read_regular_file_at(directory_fd: int, name: str, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(name, flags, dir_fd=directory_fd)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise OSError("metadata file is not a bounded regular file")
        contents = bytearray()
        while len(contents) <= limit:
            chunk = os.read(descriptor, min(65536, limit + 1 - len(contents)))
            if not chunk:
                break
            contents.extend(chunk)
        if len(contents) > limit:
            raise OSError("metadata file exceeds its size limit")
        return bytes(contents)
    finally:
        os.close(descriptor)


def ublock_filter_cache_ready(profile: Path) -> bool:
    """Check signed uBO activation and its cached EasyList marker safely."""
    profile_fd = storage_fd = default_fd = extension_fd = idb_fd = None
    try:
        profile_fd = _open_directory_chain(profile)
        inventory = json.loads(_read_regular_file_at(profile_fd, "extensions.json", UBLOCK_METADATA_FILE_LIMIT))
        prefs = _read_regular_file_at(profile_fd, "prefs.js", UBLOCK_METADATA_FILE_LIMIT).decode(
            "utf-8", errors="replace")
        if not isinstance(inventory, dict) or not isinstance(inventory.get("addons"), list):
            return False
        addons = inventory["addons"]
        addon = next((item for item in addons if isinstance(item, dict) and item.get("id") == UBLOCK_ADDON_ID), None)
        if (not addon or addon.get("active") is not True or addon.get("userDisabled") is not False
                or addon.get("signedState") not in (1, 2)):
            return False
        match = re.search(r'^user_pref\("extensions\.webextensions\.uuids",\s*(.+)\);$', prefs, re.MULTILINE)
        if match is None:
            return False
        uuids = json.loads(json.loads(match.group(1)))
        if not isinstance(uuids, dict):
            return False
        extension_uuid = uuids.get(UBLOCK_ADDON_ID)
        if not isinstance(extension_uuid, str) or not re.fullmatch(r"[a-f0-9-]{36}", extension_uuid):
            return False
        storage_fd = os.open("storage", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                             dir_fd=profile_fd)
        default_fd = os.open("default", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                             dir_fd=storage_fd)
        extension_fd = os.open(f"moz-extension+++{extension_uuid}",
                               os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                               dir_fd=default_fd)
        idb_fd = os.open("idb", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                         dir_fd=extension_fd)
        scanned = 0
        marker_found = False
        scan_deadline = time.monotonic() + UBLOCK_FILTER_CACHE_SCAN_TIMEOUT
        # Iterate lazily from the already-open IDB directory. fwalk/scandir
        # must not materialize an attacker-controlled number of entries before
        # our resource limits are applied. Blob directories are intentionally
        # ignored; the list database is stored in direct-child SQLite files.
        with os.scandir(idb_fd) as entries:
            for entry_number, entry in enumerate(entries, start=1):
                if (entry_number > UBLOCK_FILTER_CACHE_ENTRY_LIMIT
                        or time.monotonic() >= scan_deadline):
                    return False
                name = entry.name
                if not name.endswith(".sqlite"):
                    continue
                before = os.stat(name, dir_fd=idb_fd, follow_symlinks=False)
                if not stat.S_ISREG(before.st_mode) or before.st_size > UBLOCK_FILTER_CACHE_FILE_LIMIT:
                    return False
                if scanned + before.st_size > UBLOCK_FILTER_CACHE_SCAN_LIMIT:
                    return False
                flags = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                descriptor = os.open(name, flags, dir_fd=idb_fd)
                try:
                    opened = os.fstat(descriptor)
                    if (not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size
                            or opened.st_ino != before.st_ino or opened.st_dev != before.st_dev):
                        return False
                    with os.fdopen(descriptor, "rb", closefd=False) as cache_file:
                        contents = cache_file.read(UBLOCK_FILTER_CACHE_SCAN_LIMIT - scanned + 1)
                finally:
                    os.close(descriptor)
                scanned += len(contents)
                if scanned > UBLOCK_FILTER_CACHE_SCAN_LIMIT:
                    return False
                marker_found = marker_found or (
                    before.st_size >= UBLOCK_FILTER_CACHE_MIN_BYTES and b"easylist" in contents.lower())
        return marker_found
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    finally:
        for descriptor in (idb_fd, extension_fd, default_fd, storage_fd, profile_fd):
            if descriptor is not None:
                os.close(descriptor)


def wait_for_ublock_filter_cache(profile: Path, process_alive, pid: int, *, timeout: float = 8.0,
                                 minimum_startup_age: float = 3.0) -> None:
    """Gate session exposure on the signed add-on cache marker and launch grace."""
    started = time.monotonic()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_alive(pid):
            raise WorkerError("Firefox exited before uBlock filter initialization")
        if time.monotonic() - started >= minimum_startup_age and ublock_filter_cache_ready(profile):
            if not process_alive(pid):
                raise WorkerError("Firefox exited before the browser session became ready")
            return
        time.sleep(0.25)
    raise WorkerError("uBlock filter initialization did not complete")


class SessionWorker:
    def __init__(self, socket_path: str, profile_root: str, *, broker_uid: int = 10001,
                 browser_uid: int = 911, browser_gid: int = 911, stop_firefox=None,
                 restart_stream=None, launch_firefox=None, process_alive=None,
                 stream_token_ready=None,
                 manage_ownership: bool | None = None,
                 require_profile_store_quota: bool = False,
                 require_tabs_extension: bool | None = None,
                 container_generation_file: str | None = None,
                 recycle_container=None,
                 live_token_table: bool | None = None):
        self.socket_path = Path(socket_path)
        requested_root = Path(profile_root)
        if require_profile_store_quota:
            try:
                verify_profile_store(requested_root)
            except ProfileStoreError as exc:
                raise WorkerError("profile storage quota is not available") from exc
        self.profile_root = requested_root.resolve()
        self.profiles_root = self.profile_root / "profiles"
        self.users_root = self.profiles_root / "users"
        self.private_root = self.profiles_root / "private"
        self.broker_uid = broker_uid
        self.browser_uid = browser_uid
        self.browser_gid = browser_gid
        self.require_tabs_extension = (
            os.environ.get("FARSIDE_TABS_REQUIRED", "0") == "1"
            if require_tabs_extension is None else require_tabs_extension
        )
        self.stop_firefox = stop_firefox or self._stop_firefox
        self.restart_stream = restart_stream or self._restart_stream
        self.launch_firefox = launch_firefox or self._launch_firefox
        self.process_alive = process_alive or self._firefox_process_alive
        self._uses_real_firefox = launch_firefox is None
        self._firefox_launches: dict[int, subprocess.Popen[bytes]] = {}
        self._uses_default_stop = stop_firefox is None
        self.manage_ownership = os.geteuid() == 0 if manage_ownership is None else manage_ownership
        self.active_file = self.profile_root / "active.json"
        self.stream_tokens_file = self.socket_path.parent / "selkies-tokens.json"
        generation_path = container_generation_file
        if generation_path is None and require_profile_store_quota:
            generation_path = "/run/farside-local/browser-generation"
        self.container_generation_file = Path(generation_path) if generation_path else None
        self.container_generation = self._read_container_generation(required=require_profile_store_quota)
        self.recycle_container = recycle_container
        if self.recycle_container is None and self.container_generation is not None:
            self.recycle_container = self._recycle_browser_container
        self.draining = False
        self.stream_token_ready = stream_token_ready or (
            (lambda _token: True) if restart_stream is not None else self._wait_for_stream_token
        )
        self.live_token_table = (
            os.environ.get("FARSIDE_SELKIES_LIVE_TOKEN_FILE") == "1"
            if live_token_table is None else live_token_table
        )
        self._last_stream_token_probe_failure = "not attempted"
        self.active: dict[str, Any] | None = None
        self.tab_state_bridge: TabStateBridge | None = None
        self.profile_root.mkdir(parents=True, exist_ok=True)
        self.profiles_root.mkdir(mode=0o711, exist_ok=True)
        self.users_root.mkdir(mode=0o711, exist_ok=True)
        self.private_root.mkdir(mode=0o711, exist_ok=True)
        self._secure_dir(self.profile_root, 0, 0, 0o711)
        self._secure_dir(self.profiles_root, 0, 0, 0o711)
        self._secure_dir(self.users_root, 0, 0, 0o711)
        self._secure_dir(self.private_root, 0, 0, 0o711)
        self._recover()

    def _read_container_generation(self, *, required: bool) -> str | None:
        if self.container_generation_file is None:
            if required:
                raise WorkerError("browser container generation marker is required")
            return None
        marker = self.container_generation_file
        try:
            if marker.is_symlink():
                raise WorkerError("browser container generation marker cannot be a symbolic link")
            metadata = marker.stat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
                raise WorkerError("browser container generation marker permissions are unsafe")
            value = marker.read_text(encoding="ascii").strip()
        except OSError as exc:
            if required:
                raise WorkerError("browser container generation marker is unavailable") from exc
            return None
        if not CONTAINER_GENERATION_RE.fullmatch(value):
            if required:
                raise WorkerError("browser container generation marker is invalid")
            return None
        return value

    @staticmethod
    def _recycle_browser_container() -> None:
        """Ask the pinned s6-overlay init to stop this restartable container."""
        try:
            subprocess.run(["/run/s6/basedir/bin/halt"], check=True, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkerError("browser container shutdown could not be confirmed") from exc

    def _request_container_recycle(self) -> None:
        self.draining = True
        try:
            self.recycle_container()
        except Exception as exc:
            raise WorkerError("browser container recycle failed; lease remains reserved") from exc
        raise WorkerError("Firefox process identity is uncertain; browser container recycle requested")

    def _secure_dir(self, path: Path, uid: int, gid: int, mode: int) -> None:
        if path.is_symlink():
            raise WorkerError("refusing to follow a symbolic link")
        if self.manage_ownership:
            os.chown(path, uid, gid)
        os.chmod(path, mode)

    def _recover(self) -> None:
        """Stop stale processes, then purge private profiles before serving RPC."""
        # The current pinned Selkies release reconciles token-file changes and
        # closes clients whose token disappears. Older releases need a service
        # restart to revoke upgraded WebSockets.
        self._write_stream_tokens_file(None)
        if not self.live_token_table:
            self.restart_stream(required=False)
        stale = None
        try:
            stale = json.loads(self.active_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        old_generation = stale.get("containerGeneration") if isinstance(stale, dict) else None
        generation_changed = (
            isinstance(old_generation, str)
            and CONTAINER_GENERATION_RE.fullmatch(old_generation) is not None
            and self.container_generation is not None
            and old_generation != self.container_generation
        )
        if isinstance(stale, dict) and not generation_changed:
            if self._uses_default_stop:
                pid, start_time = stale.get("firefoxPid"), stale.get("firefoxStartTime")
                if isinstance(pid, int):
                    try:
                        self._kill_process_group(pid, start_time)
                    except UnsafeProcessIdentityError:
                        if self.recycle_container is None:
                            raise
                        self._request_container_recycle()
            else:
                self.stop_firefox(stale.get("firefoxPid"))
        if not generation_changed:
            try:
                self.stop_firefox(None)
            except UnsafeProcessIdentityError:
                if self.recycle_container is None:
                    raise
                self._request_container_recycle()
        self.active = None
        for path in self.private_root.iterdir():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        for path in self.users_root.iterdir():
            if path.is_dir() and not path.is_symlink():
                self._secure_dir(path, 0, 0, 0o700)
        self.active_file.unlink(missing_ok=True)

    def _write_active(self) -> None:
        if self.active is None:
            self.active_file.unlink(missing_ok=True)
            return
        if self.container_generation is not None:
            self.active["containerGeneration"] = self.container_generation
        temporary = self.active_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.active, separators=(",", ":")), encoding="utf-8")
        self._secure_dir(temporary, 0, 0, 0o600)
        os.replace(temporary, self.active_file)

    def _write_stream_tokens_file(self, token: str | None) -> None:
        """Atomically replace Selkies' root-owned token table for this lease."""
        if token is not None and not STREAM_TOKEN_RE.fullmatch(token):
            raise WorkerError("stream token is invalid")
        path = self.stream_tokens_file
        if path.is_symlink():
            raise WorkerError("refusing a symbolic-link stream token file")
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        if self.manage_ownership:
            os.chown(path.parent, 0, 0)
        os.chmod(path.parent, 0o755)
        payload = ({token: {"role": "controller", "slot": None}} if token else {})
        temporary = path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            if self.manage_ownership:
                os.fchown(descriptor, 0, 0)
            os.fchmod(descriptor, 0o444)
            with os.fdopen(descriptor, "w", encoding="utf-8", closefd=False) as handle:
                json.dump(payload, handle, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
        if self.manage_ownership:
            os.chown(path, 0, 0)
        os.chmod(path, 0o444)

    def _wait_for_stream_token(self, token: str, *, timeout: float = 12.0) -> bool:
        """Confirm the live Selkies process accepts this generation's token."""
        import base64
        import hashlib

        encoded_token = base64.urlsafe_b64encode(token.encode("ascii")).decode("ascii").rstrip("=")
        origin = os.environ.get("FARSIDE_PUBLIC_ORIGIN", "").strip()
        if not origin:
            configured_origins = os.environ.get("FARSIDE_ALLOWED_ORIGINS", "")
            origin = next((value.strip().strip("'") for value in configured_origins.split(",")
                           if value.strip().strip("'") not in {"", "'self'", "none"}),
                          "http://127.0.0.1:3000")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._last_stream_token_probe_failure = "waiting for Selkies readiness response"
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            expected_accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            try:
                with socket.create_connection(("127.0.0.1", 3000), timeout=0.75) as connection:
                    connection.settimeout(0.75)
                    request = (
                        "GET /engine/api/websockets HTTP/1.1\r\n"
                        "Host: 127.0.0.1:3000\r\n"
                        f"Origin: {origin}\r\n"
                        "Connection: Upgrade\r\n"
                        "Upgrade: websocket\r\n"
                        "Sec-WebSocket-Version: 13\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n"
                        f"Sec-WebSocket-Protocol: selkies, selkies.token.{encoded_token}\r\n\r\n"
                    )
                    connection.sendall(request.encode("ascii"))
                    response = bytearray()
                    while b"\r\n\r\n" not in response and len(response) < 8192:
                        chunk = connection.recv(2048)
                        if not chunk:
                            break
                        response.extend(chunk)
                    header_block, separator, pending_bytes = bytes(response).partition(b"\r\n\r\n")
                    if not separator:
                        self._last_stream_token_probe_failure = "incomplete WebSocket upgrade response"
                        continue
                    headers = header_block.decode("latin-1")
                    header_lines = headers.split("\r\n")
                    if header_lines:
                        status_line = header_lines[0][:80]
                        if " 101 " not in status_line:
                            self._last_stream_token_probe_failure = f"unexpected handshake response {status_line}"
                    response_headers = {
                        name.lower(): value.strip()
                        for line in header_lines[1:]
                        if ":" in line
                        for name, value in [line.split(":", 1)]
                    }
                    if (header_lines and " 101 " in header_lines[0]
                            and response_headers.get("sec-websocket-accept") == expected_accept
                            and response_headers.get("sec-websocket-protocol") == "selkies"):
                        pending = bytearray(pending_bytes)

                        def receive_exact(size: int) -> bytes:
                            while len(pending) < size:
                                chunk = connection.recv(max(2048, size - len(pending)))
                                if not chunk:
                                    raise OSError("Selkies closed before authenticating the stream token")
                                pending.extend(chunk)
                            value = bytes(pending[:size])
                            del pending[:size]
                            return value

                        authenticated = False
                        token_not_provisioned_yet = False
                        frame_deadline = time.monotonic() + min(timeout, 2.0)
                        while time.monotonic() < frame_deadline:
                            first, second = receive_exact(2)
                            opcode = first & 0x0F
                            masked = bool(second & 0x80)
                            payload_size = second & 0x7F
                            if payload_size == 126:
                                payload_size = struct.unpack("!H", receive_exact(2))[0]
                            elif payload_size == 127:
                                payload_size = struct.unpack("!Q", receive_exact(8))[0]
                            if masked or payload_size > 8192:
                                self._last_stream_token_probe_failure = "invalid Selkies readiness frame shape"
                                return False
                            payload = receive_exact(payload_size)
                            if opcode == 8:  # close: Selkies rejected the token or ended the session
                                if len(payload) >= 2 and struct.unpack("!H", payload[:2])[0] in (4001, 4002):
                                    self._last_stream_token_probe_failure = "Selkies has not applied the active token yet"
                                    token_not_provisioned_yet = True
                                    break
                                close_code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 0
                                self._last_stream_token_probe_failure = f"Selkies closed the readiness socket with code {close_code}"
                                return False
                            if opcode == 9:  # ping
                                mask = os.urandom(4)
                                pong = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
                                connection.sendall(bytes((0x8A, 0x80 | len(payload))) + mask + pong)
                                continue
                            if opcode != 1:  # reject binary, continuation, and legacy server responses
                                self._last_stream_token_probe_failure = f"unexpected Selkies readiness opcode {opcode}"
                                return False
                            try:
                                message = payload.decode("utf-8")
                                # Current Selkies sends MODE, access verdict,
                                # and display setup frames before AUTH_SUCCESS.
                                # Ignore those protocol setup messages, but do
                                # not grant readiness until controller authority
                                # is explicitly confirmed.
                                if not message.startswith("AUTH_SUCCESS,"):
                                    self._last_stream_token_probe_failure = f"waiting for AUTH_SUCCESS after {message[:32]!r}"
                                    continue
                                auth = json.loads(message.partition(",")[2])
                            except (UnicodeDecodeError, ValueError):
                                self._last_stream_token_probe_failure = "invalid Selkies AUTH_SUCCESS payload"
                                return False
                            authenticated = (isinstance(auth, dict)
                                              and auth.get("role") == "controller"
                                              and auth.get("slot") is None)
                            break
                        if token_not_provisioned_yet:
                            # The pinned image applies atomic token-file
                            # replacements asynchronously; retry explicit
                            # invalid-token closes until the readiness deadline.
                            time.sleep(0.2)
                            continue
                        if not authenticated:
                            self._last_stream_token_probe_failure = "Selkies did not confirm controller authority"
                            return False
                        # Selkies accepted this token and granted controller
                        # authority. Close normally without sending input.
                        mask = os.urandom(4)
                        close_payload = struct.pack("!H", 1000)
                        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(close_payload))
                        connection.sendall(bytes((0x88, 0x80 | len(close_payload))) + mask + masked)
                        return authenticated
                    if header_lines and " 101 " in header_lines[0]:
                        self._last_stream_token_probe_failure = (
                            "invalid WebSocket upgrade headers "
                            f"(accept={response_headers.get('sec-websocket-accept') is not None}, "
                            f"protocol={response_headers.get('sec-websocket-protocol', 'missing')[:32]})"
                        )
            except (OSError, TimeoutError, ValueError) as exc:
                self._last_stream_token_probe_failure = f"Selkies readiness probe failed: {type(exc).__name__}"
            time.sleep(0.2)
        return False

    def _profile_for(self, user_id: str, mode: str, session_id: str) -> Path:
        if not USER_RE.fullmatch(user_id) or not SESSION_RE.fullmatch(session_id):
            raise WorkerError("invalid identity")
        if mode == "persistent":
            path = self.users_root / user_id
            path.mkdir(mode=0o700, exist_ok=True)
        elif mode == "private":
            path = self.private_root / session_id
            path.mkdir(mode=0o700, exist_ok=False)
        else:
            raise WorkerError("unsupported profile mode")
        if path.is_symlink() or path.resolve().parent != path.parent.resolve():
            raise WorkerError("profile path is unsafe")
        self._secure_dir(path, self.browser_uid, self.browser_gid, 0o700)
        downloads = path / "Downloads"
        downloads.mkdir(mode=0o700, exist_ok=True)
        self._secure_dir(downloads, self.browser_uid, self.browser_gid, 0o700)
        session_tmp = path / "tmp"
        session_tmp.mkdir(mode=0o700, exist_ok=True)
        self._secure_dir(session_tmp, self.browser_uid, self.browser_gid, 0o700)
        return path

    def _launch_firefox(self, profile: Path, *, startup_url: str = "about:blank") -> int:
        env = os.environ.copy()
        for name in ("PASSWORD", "CUSTOM_USER", "SELKIES_AUTH_TOKEN", "SELKIES_MASTER_TOKEN"):
            env.pop(name, None)
        xdg_root = profile / ".xdg"
        xdg_root.mkdir(mode=0o700, exist_ok=True)
        self._secure_dir(xdg_root, self.browser_uid, self.browser_gid, 0o700)
        for name in ("config", "cache", "data", "runtime"):
            xdg_path = xdg_root / name
            xdg_path.mkdir(mode=0o700, exist_ok=True)
            self._secure_dir(xdg_path, self.browser_uid, self.browser_gid, 0o700)
        env["XAUTHORITY"] = str(self._copy_xauthority_for_profile(profile))
        env["HOME"] = str(profile)
        env["TMPDIR"] = str(profile / "tmp")
        env["XDG_CONFIG_HOME"] = str(profile / ".xdg" / "config")
        env["XDG_CACHE_HOME"] = str(profile / ".xdg" / "cache")
        env["XDG_DATA_HOME"] = str(profile / ".xdg" / "data")
        env["XDG_RUNTIME_DIR"] = str(profile / ".xdg" / "runtime")
        # The profile's private runtime directory does not contain Selkies' sound server.
        env["PULSE_CLIENTCONFIG"] = "/etc/farside/pulse-client.conf"
        env["DISPLAY"] = env.get("DISPLAY", ":1")

        process = subprocess.Popen(
            ["/usr/bin/python3", "/usr/local/bin/farside-firefox-launcher", str(profile), startup_url],
            env=env, close_fds=True, start_new_session=True, stdin=subprocess.PIPE,
            user=self.browser_uid, group=self.browser_gid, extra_groups=[], umask=0o077,
        )
        self._firefox_launches[process.pid] = process
        return process.pid

    def _copy_xauthority_for_profile(self, profile: Path) -> Path:
        """Give Firefox only its X server cookie inside the private lease tree."""
        configured = os.environ.get("XAUTHORITY")
        if not configured:
            raise WorkerError("X server authority file is unavailable")
        source_path = Path(configured)
        try:
            source_fd = os.open(source_path, os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise WorkerError("X server authority file is unavailable") from exc
        target_path = profile / ".xdg" / "Xauthority"
        temporary_path = target_path.with_suffix(".tmp")
        try:
            metadata = os.fstat(source_fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size <= 0 or metadata.st_size > 65536:
                raise WorkerError("X server authority file is invalid")
            target_fd = os.open(
                temporary_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                if self.manage_ownership:
                    os.fchown(target_fd, self.browser_uid, self.browser_gid)
                os.fchmod(target_fd, 0o400)
                remaining = metadata.st_size
                while remaining:
                    chunk = os.read(source_fd, min(4096, remaining))
                    if not chunk:
                        raise WorkerError("X server authority file changed while copying")
                    view = memoryview(chunk)
                    while view:
                        written = os.write(target_fd, view)
                        view = view[written:]
                    remaining -= len(chunk)
                os.fsync(target_fd)
            finally:
                os.close(target_fd)
            os.replace(temporary_path, target_path)
            if self.manage_ownership:
                os.chown(target_path, self.browser_uid, self.browser_gid)
            os.chmod(target_path, 0o400)
            return target_path
        except OSError as exc:
            raise WorkerError("X server authority file could not be isolated") from exc
        finally:
            os.close(source_fd)
            temporary_path.unlink(missing_ok=True)

    def _authorize_firefox_launcher(self, pid: int) -> None:
        """Release the launcher only after its PID is durably stored in the lease."""
        process = self._firefox_launches.get(pid)
        if process is None:
            # The normal process identity may already be available in a test
            # harness that substitutes the launcher; production always stores it.
            return
        try:
            persisted = json.loads(self.active_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self._terminate_starting_launcher(pid)
            raise WorkerError("Firefox launcher lease could not be verified") from exc
        if not isinstance(persisted, dict) or persisted.get("firefoxPid") != pid:
            self._terminate_starting_launcher(pid)
            raise WorkerError("Firefox launcher PID is not persisted in the active lease")
        if process.stdin is None:
            self._terminate_starting_launcher(pid)
            raise WorkerError("Firefox launcher authorization channel is unavailable")
        try:
            process.stdin.write(b"launch\n")
            process.stdin.flush()
            process.stdin.close()
        except (OSError, BrokenPipeError, ValueError) as exc:
            self._terminate_starting_launcher(pid)
            raise WorkerError("Firefox launcher did not accept its persisted lease") from exc

    @staticmethod
    def _probe_window(enable: bool) -> None:
        """Open or close the egress sidecar's short UID 911 loopback lease."""
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            "http://127.0.0.1:3031/probe-window",
            data=b"{}" if enable else None,
            headers={"Content-Type": "application/json"},
            method="POST" if enable else "DELETE",
        )
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=2) as response:
                if response.status != 200:
                    raise WorkerError("egress probe window request was rejected")
        except (OSError, urllib.error.URLError) as exc:
            raise WorkerError("egress probe window is unavailable") from exc

    def _navigate_firefox(self, address: str) -> None:
        deadline = time.monotonic() + 10
        window_id = ""
        while time.monotonic() < deadline:
            result = subprocess.run(["/usr/bin/xdotool", "search", "--onlyvisible", "--class", "firefox"],
                                    check=False, capture_output=True, text=True, timeout=3)
            window_id = result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else ""
            if window_id.isdigit():
                break
            time.sleep(0.1)
        if not window_id.isdigit():
            raise WorkerError("Firefox window is not available for the readiness probe")
        subprocess.run(["/usr/bin/xdotool", "windowfocus", "--sync", window_id], check=True, timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["/usr/bin/xdotool", "key", "ctrl+l"], check=True, timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["/usr/bin/xdotool", "type", "--clearmodifiers", "--delay", "0", "--", address], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["/usr/bin/xdotool", "key", "Return"], check=True, timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _wait_for_live_filter_decision(self, probe: UBlockReadinessProbe, firefox_pid: int,
                                       deadline: float) -> None:
        try:
            probe.wait(self.process_alive, firefox_pid, timeout=max(0.0, deadline - time.monotonic()))
            if not self.process_alive(firefox_pid):
                raise WorkerError("Firefox exited before browser session readiness")
            # The probe is an internal first navigation. Return the browser to
            # a blank page before the broker makes the stream attachable.
            self._navigate_firefox("about:blank")
        except Exception as exc:
            if isinstance(exc, WorkerError):
                raise
            raise WorkerError(f"current Firefox process did not pass the uBlock readiness probe: {exc}") from exc

    @staticmethod
    def _process_identity(pid: Any) -> dict[str, Any] | None:
        """Read identity for a Firefox session leader without trusting its PID alone."""
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
            return None
        try:
            proc = Path(f"/proc/{pid}")
            status = (proc / "status").read_text(encoding="utf-8")
            uid = int(next(line for line in status.splitlines() if line.startswith("Uid:")).split()[1])
            raw_stat = (proc / "stat").read_text(encoding="utf-8")
            # comm is parenthesized and may contain spaces; parse fields after its final ')'.
            fields = raw_stat[raw_stat.rfind(")") + 2:].split()
            state, process_group, session_id, start_time = fields[0], int(fields[2]), int(fields[3]), int(fields[19])
            command = (proc / "comm").read_text(encoding="utf-8").strip()
            if uid != 911 or state == "Z" or process_group != pid or session_id != pid or not command.startswith("firefox"):
                return None
            return {"uid": uid, "processGroup": process_group, "sessionId": session_id,
                    "startTime": start_time, "command": command}
        except (OSError, StopIteration, ValueError, IndexError):
            return None

    def _wait_for_firefox_identity(self, pid: Any, *, timeout: float = 10.0) -> dict[str, Any]:
        """Wait for the launcher to exec Firefox before recording the lease leader."""
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
            raise WorkerError("Firefox launcher returned an invalid process ID")
        identity = self._process_identity(pid)
        if identity is not None:
            self._firefox_launches.pop(pid, None)
            return identity
        process = self._firefox_launches.get(pid) if isinstance(pid, int) and not isinstance(pid, bool) else None
        if process is None:
            raise WorkerError("Firefox launcher process handle is unavailable")
        deadline = time.monotonic() + timeout
        while True:
            if process.poll() is not None:
                self._firefox_launches.pop(pid, None)
                raise WorkerError("Firefox exited during startup")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._terminate_starting_launcher(pid)
                raise WorkerError("Firefox process identity could not be confirmed before the startup deadline")
            time.sleep(min(0.05, remaining))
            identity = self._process_identity(pid)
            if identity is not None:
                self._firefox_launches.pop(pid, None)
                return identity

    def _terminate_starting_launcher(self, pid: int) -> None:
        """Stop only the direct child still running the trusted Python launcher."""
        process = self._firefox_launches.pop(pid, None)
        if process is None:
            raise WorkerError("unverified Firefox launcher handle is unavailable")
        try:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkerError("unverified Firefox launcher could not be stopped") from exc

    @staticmethod
    def _process_group_identity_matches(pid: int, expected_start_time: int, proc_root: str = "/proc") -> bool:
        """Prove the original Firefox leader still owns this PGID."""
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return False
        leader = Path(proc_root) / str(pid)
        try:
            raw_stat = (leader / "stat").read_text(encoding="utf-8")
        except OSError:
            raw_stat = ""
        if raw_stat:
            try:
                status = (leader / "status").read_text(encoding="utf-8")
                uid = int(next(line for line in status.splitlines() if line.startswith("Uid:")).split()[1])
                fields = raw_stat[raw_stat.rfind(")") + 2:].split()
                command = (leader / "comm").read_text(encoding="utf-8").strip()
                return (uid == 911 and command.startswith("firefox")
                        and int(fields[2]) == pid and int(fields[3]) == pid
                        and int(fields[19]) == expected_start_time)
            except (OSError, StopIteration, ValueError, IndexError):
                return False
        # Once the leader is gone, a same-UID process in the numeric session
        # does not prove it belongs to this persisted lease. Do not signal it.
        return False

    @classmethod
    def _kill_process_group(cls, pid: Any, expected_start_time: Any) -> None:
        if not isinstance(pid, int) or pid <= 1:
            return
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return
        if isinstance(expected_start_time, bool) or not isinstance(expected_start_time, int):
            raise UnsafeProcessIdentityError("Firefox process identity is unavailable; refusing to signal its process group")
        if not cls._process_group_identity_matches(pid, expected_start_time):
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return
            raise UnsafeProcessIdentityError("Firefox PID or session identity changed; refusing to signal an unrelated process group")
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            cls._reap_direct_child(pid)
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        # Before escalating, revalidate the same leader. If it disappeared while
        # descendants remain, fail closed instead of trusting a bare PGID.
        if not cls._process_group_identity_matches(pid, expected_start_time):
            raise UnsafeProcessIdentityError("Firefox process group could not be safely identified after SIGTERM")
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            cls._reap_direct_child(pid)
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        cls._reap_direct_child(pid)
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return
        raise UnsafeProcessIdentityError("Firefox process group remained after SIGKILL")

    @staticmethod
    def _reap_direct_child(pid: int) -> None:
        """Reap the Firefox leader when it exits; zombies keep a process group alive."""
        try:
            os.waitpid(pid, os.WNOHANG)
        except (ChildProcessError, ProcessLookupError):
            pass

    def _stop_firefox(self, pid: Any, expected_start_time: Any = None) -> None:
        if pid is not None:
            self._kill_process_group(pid, expected_start_time)
            return
        # Recovery may occur after the active metadata was truncated. Firefox
        # is the only process that runs as this browser UID outside its service.
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                status_text = (entry / "status").read_text(encoding="utf-8")
                uid_line = next(line for line in status_text.splitlines() if line.startswith("Uid:"))
                uid = int(uid_line.split()[1])
                comm = (entry / "comm").read_text(encoding="utf-8").strip()
                stat_text = (entry / "stat").read_text(encoding="utf-8")
                stat_fields = stat_text[stat_text.rfind(")") + 2:].split()
                group = int(stat_fields[2])
                session_id = int(stat_fields[3])
                start_time = int(stat_fields[19])
            except (OSError, StopIteration, ValueError, IndexError):
                continue
            if uid == self.browser_uid and comm.startswith("firefox") and group == session_id:
                if group == int(entry.name) and comm.startswith("firefox"):
                    self._kill_process_group(group, start_time)
                else:
                    raise UnsafeProcessIdentityError("Firefox session has surviving processes but no verifiable leader")

    def _firefox_process_alive(self, pid: Any) -> bool:
        """Confirm the leased Firefox leader still exists and has not become a zombie."""
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
            return False
        return self._process_identity(pid) is not None

    def _stop_session_firefox(self, session: dict[str, Any]) -> None:
        pid = session.get("firefoxPid")
        try:
            if self._uses_default_stop:
                self._stop_firefox(pid, session.get("firefoxStartTime"))
            else:
                self.stop_firefox(pid)
        except UnsafeProcessIdentityError:
            if self.recycle_container is None:
                raise
            self._request_container_recycle()

    def _stop_tab_state_bridge(self, session: dict[str, Any] | None = None) -> None:
        bridge = self.tab_state_bridge
        if bridge is None:
            return
        if session is not None and bridge.session_id != session.get("sessionId"):
            return
        bridge.close()
        self.tab_state_bridge = None

    def _wait_for_tabs_extension(self, firefox_pid: int, *, timeout: float = TAB_EXTENSION_READY_TIMEOUT_SECONDS) -> None:
        if not self.require_tabs_extension:
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.process_alive(firefox_pid):
                raise WorkerError("Firefox exited before the tabs extension became ready")
            bridge = self.tab_state_bridge
            if bridge is not None:
                state = bridge.state()
                if state.get("fresh") is True and state.get("observedAt") is not None:
                    return
            time.sleep(0.2)
        raise WorkerError("Firefox tabs extension did not provide its first snapshot")

    def _retire_crashed_session(self, session: dict[str, Any]) -> None:
        """Revoke streaming and clean the lease before allowing another owner."""
        session_id = session.get("sessionId")
        self._write_stream_tokens_file(None)
        if not self.live_token_table:
            self._restart_stream_or_recycle_container()
        # The Firefox leader may have exited while content processes remain in
        # its process group; reap that complete process tree before lease reuse.
        self._stop_session_firefox(session)
        self._stop_tab_state_bridge(session)
        path = Path(session.get("profile", "")).resolve()
        if session.get("mode") == "private":
            if path.parent != self.private_root.resolve() or path.is_symlink():
                raise WorkerError("private profile path escaped its root")
            shutil.rmtree(path)
            if path.exists():
                raise WorkerError("private profile cleanup was not confirmed")
        elif session.get("mode") == "persistent":
            if path.parent != self.users_root.resolve() or path.is_symlink():
                raise WorkerError("persistent profile path escaped its root")
            self._secure_dir(path, 0, 0, 0o700)
        else:
            raise WorkerError("active profile mode is invalid")
        self.active = None
        self._write_active()
        self.failed_session_id = session_id

    def _restart_stream_or_recycle_container(self) -> None:
        """Never leave upgraded stream sockets alive after revocation fails."""
        try:
            self.restart_stream(required=True)
        except WorkerError:
            if self.recycle_container is None:
                raise
            # A whole-container restart tears down upgraded sockets even when
            # Firefox itself is still alive, then recovers the lease safely.
            self._request_container_recycle()

    def _restart_stream(self, *, required: bool = True) -> None:
        """Restart the supervised Selkies service to revoke upgraded sockets."""
        old_pids: set[int] = set()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                uid = int(next(line for line in (entry / "status").read_text().splitlines() if line.startswith("Uid:")).split()[1])
                comm = (entry / "comm").read_text().strip()
            except (OSError, StopIteration, ValueError, IndexError):
                continue
            if uid == self.browser_uid and comm == "selkies":
                old_pids.add(int(entry.name))
        if not old_pids:
            if required:
                raise WorkerError("stream service is not running")
            return
        try:
            subprocess.run(["/command/s6-svc", "-k", "/run/service/svc-selkies"],
                           check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkerError("stream service could not be restarted") from exc
        deadline = time.monotonic() + 15
        replacement_seen = False
        while time.monotonic() < deadline:
            current: set[int] = set()
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    uid = int(next(line for line in (entry / "status").read_text().splitlines() if line.startswith("Uid:")).split()[1])
                    comm = (entry / "comm").read_text().strip()
                except (OSError, StopIteration, ValueError, IndexError):
                    continue
                if uid == self.browser_uid and comm == "selkies":
                    current.add(int(entry.name))
            if current and not (current & old_pids):
                replacement_seen = True
                break
            time.sleep(0.1)
        if not replacement_seen and required:
            raise WorkerError("stream service did not restart after revocation")

    def handle(self, message: dict[str, Any]) -> dict[str, Any]:
        operation = message.get("op")
        if self.draining:
            raise WorkerError("browser container is draining for safe process cleanup")
        if operation == "health":
            # A worker response proves that the controller is responsive. Do
            # not inspect Firefox here: `status` owns crash retirement and may
            # remove a private profile as part of that recovery path.
            return {"ready": True}
        if operation == "status":
            failed_session_id = getattr(self, "failed_session_id", None)
            if self.active is not None and not self.process_alive(self.active.get("firefoxPid")):
                crashed = self.active
                self._retire_crashed_session(crashed)
                failed_session_id = crashed.get("sessionId")
            return {"active": self.active is not None,
                    "sessionId": self.active.get("sessionId") if self.active else None,
                    "streamToken": self.active.get("streamToken") if self.active else None,
                    "failedSessionId": failed_session_id}
        if operation == "start":
            session_id, user_id, mode, stream_token = (message.get("sessionId"), message.get("userId"),
                                                       message.get("mode"), message.get("streamToken"))
            if not all(isinstance(value, str) for value in (session_id, user_id, mode, stream_token)):
                raise WorkerError("invalid session request")
            if not STREAM_TOKEN_RE.fullmatch(stream_token):
                raise WorkerError("invalid stream token")
            if self.active and self.active.get("sessionId") == session_id:
                if not self.process_alive(self.active.get("firefoxPid")):
                    self._retire_crashed_session(self.active)
                    raise WorkerError("Firefox session exited and was cleaned up")
                if self.active.get("streamToken") != stream_token:
                    raise WorkerError("session stream token does not match its active lease")
                return {"started": True, "sessionId": session_id}
            if self.active is not None:
                raise WorkerError("worker is occupied")
            profile = self._profile_for(user_id, mode, session_id)
            # Persist the unready lease before granting Selkies authority. Any
            # failure remains visible to status/retry and cannot free capacity.
            self.active = {"sessionId": session_id, "userId": user_id, "mode": mode,
                           "profile": str(profile), "firefoxPid": None,
                           "firefoxStartTime": None, "streamToken": stream_token}
            self._write_active()
            try:
                self._write_stream_tokens_file(stream_token)
                if not self.live_token_table:
                    self.restart_stream(required=True)
                if not self.stream_token_ready(stream_token):
                    raise WorkerError(
                        "Selkies did not accept the active lease token: "
                        f"{self._last_stream_token_probe_failure}"
                    )
                self._stop_tab_state_bridge()
                bridge = TabStateBridge(profile, session_id, browser_uid=self.browser_uid,
                                        browser_gid=self.browser_gid)
                bridge.start()
                self.tab_state_bridge = bridge
                firefox_pid = self.launch_firefox(profile)
                self.active["firefoxPid"] = firefox_pid
                self._write_active()
                if self._uses_real_firefox:
                    self._authorize_firefox_launcher(firefox_pid)
                    identity = self._wait_for_firefox_identity(firefox_pid)
                else:
                    identity = None
                self.active["firefoxStartTime"] = identity["startTime"] if identity else None
                self._write_active()
                if self._uses_real_firefox and identity is None:
                    raise WorkerError("Firefox process identity could not be confirmed")
                if self._uses_real_firefox:
                    wait_for_ublock_filter_cache(profile, self.process_alive, firefox_pid)
                    probe = UBlockReadinessProbe()
                    probe_window_open = False
                    try:
                        probe_url = probe.start()
                        # Treat the lease as possibly active before sending
                        # the request: the sidecar can install the rule even
                        # when its response is lost.
                        probe_window_open = True
                        self._probe_window(True)
                        self._navigate_firefox(probe_url)
                        # Start the readiness clock after the probe is loaded;
                        # navigation and the controller call must not consume
                        # the filter compilation/retry budget.
                        probe_deadline = time.monotonic() + READINESS_TIMEOUT_SECONDS
                        self._wait_for_live_filter_decision(probe, firefox_pid, probe_deadline)
                    finally:
                        try:
                            probe.close()
                        finally:
                            if probe_window_open:
                                self._probe_window(False)
                self._wait_for_tabs_extension(firefox_pid)
            except Exception as exc:
                try:
                    self._retire_crashed_session(self.active)
                except Exception:
                    # Cleanup uncertainty is represented by the retained active
                    # lease and profile; the broker will keep capacity reserved.
                    pass
                if isinstance(exc, WorkerError):
                    raise
                raise WorkerError("Firefox startup or filesystem sandbox enforcement failed") from exc
            self.failed_session_id = None
            return {"started": True, "sessionId": session_id}
        if operation == "navigate":
            session_id, address = message.get("sessionId"), message.get("address")
            if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
                raise WorkerError("invalid session request")
            if not isinstance(address, str) or not address or len(address) > 2048 or any(ord(char) < 32 or ord(char) == 127 for char in address):
                raise WorkerError("invalid navigation address")
            try:
                parsed = urlsplit(address)
                hostname, port = parsed.hostname, parsed.port
            except ValueError as exc:
                raise WorkerError("invalid navigation address") from exc
            if parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None or parsed.password is not None:
                raise WorkerError("only HTTP(S) navigation is allowed")
            if port is not None and port != (80 if parsed.scheme == "http" else 443):
                raise WorkerError("only standard HTTP(S) ports are allowed")
            normalized_host = hostname.rstrip(".").casefold()
            if normalized_host == "localhost" or normalized_host.endswith((".localhost", ".local", ".internal")):
                raise WorkerError("private navigation destinations are not allowed")
            try:
                ip = ipaddress.ip_address(normalized_host)
            except ValueError:
                ip = None
            if ip is not None and not ip.is_global:
                raise WorkerError("private navigation destinations are not allowed")
            if self.active is None or self.active.get("sessionId") != session_id:
                raise WorkerError("session does not own worker")
            if not self.process_alive(self.active.get("firefoxPid")):
                self._retire_crashed_session(self.active)
                raise WorkerError("Firefox session exited and was cleaned up")
            try:
                self._navigate_firefox(address)
            except (OSError, subprocess.SubprocessError) as exc:
                raise WorkerError("Firefox navigation input failed") from exc
            return {"navigated": True, "sessionId": session_id}
        if operation == "tabs":
            session_id = message.get("sessionId")
            if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
                raise WorkerError("invalid session request")
            if self.active is None or self.active.get("sessionId") != session_id:
                raise WorkerError("session does not own worker")
            if not self.process_alive(self.active.get("firefoxPid")):
                self._retire_crashed_session(self.active)
                raise WorkerError("Firefox session exited and was cleaned up")
            bridge = self.tab_state_bridge
            if bridge is None or bridge.session_id != session_id:
                return {"tabs": [], "fresh": False, "observedAt": None, "sessionId": session_id}
            return {**bridge.state(), "sessionId": session_id}
        if operation == "browser_action":
            session_id, action = message.get("sessionId"), message.get("action")
            if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
                raise WorkerError("invalid session request")
            shortcuts = {
                "back": "alt+Left", "forward": "alt+Right", "reload": "ctrl+r", "new-tab": "ctrl+t",
                "stop-loading": "Escape", "close-tab": "ctrl+w",
                "history": "ctrl+h", "bookmarks": "ctrl+b", "bookmark-page": "ctrl+d",
            }
            if not isinstance(action, str) or action not in shortcuts:
                raise WorkerError("unsupported browser action")
            if self.active is None or self.active.get("sessionId") != session_id:
                raise WorkerError("session does not own worker")
            if not self.process_alive(self.active.get("firefoxPid")):
                self._retire_crashed_session(self.active)
                raise WorkerError("Firefox session exited and was cleaned up")
            try:
                active_result = subprocess.run(["/usr/bin/xdotool", "getactivewindow"], check=False,
                                               capture_output=True, text=True, timeout=3)
                active_window = active_result.stdout.strip() if active_result.returncode == 0 else ""
                active_class = ""
                if active_window.isdigit():
                    try:
                        active_class = subprocess.run(
                            ["/usr/bin/xdotool", "getwindowclassname", active_window],
                            check=True, capture_output=True, text=True, timeout=3,
                        ).stdout.strip()
                    except subprocess.SubprocessError:
                        active_window = ""
                if active_window.isdigit() and active_class.casefold() == "firefox":
                    window_id = active_window
                else:
                    windows = subprocess.run(["/usr/bin/xdotool", "search", "--onlyvisible", "--class", "firefox"],
                                             check=True, capture_output=True, text=True, timeout=3)
                    candidates = sorted({item for item in windows.stdout.splitlines() if item.isdigit()}, key=int)
                    if not candidates:
                        raise WorkerError("Firefox window is not available")
                    window_id = candidates[0]
                subprocess.run(["/usr/bin/xdotool", "windowfocus", "--sync", window_id], check=True,
                               timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(["/usr/bin/xdotool", "key", "--clearmodifiers", shortcuts[action]], check=True,
                               timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError, IndexError) as exc:
                raise WorkerError("Firefox browser action failed") from exc
            return {"performed": True, "action": action, "sessionId": session_id}
        if operation == "stop":
            session_id = message.get("sessionId")
            if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
                raise WorkerError("invalid session request")
            if self.active is None:
                return {"stopped": True, "sessionId": session_id}
            if self.active.get("sessionId") != session_id:
                raise WorkerError("session does not own worker")
            previous = self.active
            self._write_stream_tokens_file(None)
            if not self.live_token_table:
                self._restart_stream_or_recycle_container()
            self._stop_session_firefox(previous)
            self._stop_tab_state_bridge(previous)
            path = Path(previous["profile"]).resolve()
            if previous["mode"] == "private":
                if path.parent not in {self.private_root.resolve()} or path.is_symlink():
                    raise WorkerError("private profile path escaped its root")
                shutil.rmtree(path)
                if path.exists():
                    raise WorkerError("private profile cleanup was not confirmed")
            else:
                if path.parent != self.users_root.resolve() or path.is_symlink():
                    raise WorkerError("persistent profile path escaped its root")
                self._secure_dir(path, 0, 0, 0o700)
            self.active = None
            self._write_active()
            return {"stopped": True, "sessionId": session_id, "cleaned": True, "streamReset": True}
        raise WorkerError("unsupported operation")

    def serve_forever(self) -> None:
        health_path = Path(str(self.socket_path) + WORKER_HEALTH_SOCKET_SUFFIX)
        health_server = self._bind_worker_socket(health_path)
        try:
            server = self._bind_worker_socket(self.socket_path)
        except BaseException:
            health_server.close()
            health_path.unlink(missing_ok=True)
            raise
        health_server.settimeout(0.5)
        health_stop = threading.Event()
        health_thread = threading.Thread(
            target=self._serve_health_forever,
            args=(health_server, health_stop),
            name="farside-worker-health",
            daemon=True,
        )
        health_thread.start()
        try:
            while True:
                connection, _ = server.accept()
                with connection:
                    self._serve_connection(connection)
        finally:
            server.close()
            health_stop.set()
            health_server.close()
            health_thread.join(timeout=1)
            self.socket_path.unlink(missing_ok=True)
            health_path.unlink(missing_ok=True)

    def _bind_worker_socket(self, path: Path) -> socket.socket:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if not stat.S_ISSOCK(path.stat().st_mode):
                raise RuntimeError("refusing to replace non-socket IPC path")
            path.unlink()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(str(path))
            os.chown(path, 0, self.broker_uid)
            os.chmod(path, 0o660)
            server.listen(8)
            return server
        except BaseException:
            server.close()
            path.unlink(missing_ok=True)
            raise

    def _serve_health_forever(self, server: socket.socket, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                connection, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with connection:
                self._serve_connection(connection, health_only=True)

    def _serve_connection(self, connection: socket.socket, *, health_only: bool = False) -> None:
        if not hasattr(socket, "SO_PEERCRED"):
            return self._reply(connection, {"error": "peer credentials unavailable"})
        try:
            _pid, uid, _gid = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except OSError:
            return self._reply(connection, {"error": "peer credentials unavailable"})
        if uid != self.broker_uid:
            return self._reply(connection, {"error": "peer denied"})
        chunks = bytearray()
        while len(chunks) <= MAX_MESSAGE:
            part = connection.recv(min(1024, MAX_MESSAGE + 1 - len(chunks)))
            if not part or b"\n" in part:
                chunks.extend(part.split(b"\n", 1)[0])
                break
            chunks.extend(part)
        if len(chunks) > MAX_MESSAGE:
            return self._reply(connection, {"error": "request too large"})
        request: Any = None
        try:
            request = json.loads(chunks)
            if not isinstance(request, dict) or set(request) - {"op", "sessionId", "userId", "mode", "streamToken", "address", "action"}:
                raise WorkerError("invalid request shape")
            if health_only and request.get("op") != "health":
                raise WorkerError("health socket only accepts health checks")
            result = self.handle(request)
            self._reply(connection, {"ok": True, **result})
        except (ValueError, WorkerError, OSError) as exc:
            if isinstance(request, dict) and request.get("op") == "start":
                print(f"Firefox session startup rejected: {exc}", file=sys.stderr, flush=True)
            self._reply(connection, {"ok": False, "error": str(exc)})

    @staticmethod
    def _reply(connection: socket.socket, result: dict[str, Any]) -> None:
        try:
            # Preserve the already byte-bounded UTF-8 snapshot instead of
            # escaping every non-ASCII character into a larger ASCII payload.
            connection.sendall(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n")
        except OSError:
            # A timed-out/disconnected caller must not terminate the worker.
            return


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", default="/run/farside/session.sock")
    parser.add_argument("--profile-root", default="/farside-data")
    parser.add_argument("--broker-uid", type=int, default=10001)
    parser.add_argument("--browser-uid", type=int, default=911)
    parser.add_argument("--browser-gid", type=int, default=911)
    parser.add_argument("--require-profile-store-quota", action="store_true")
    parser.add_argument("--require-tabs-extension", action="store_true")
    parser.add_argument("--container-generation-file")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("session worker must run as container root to enforce profile ownership")
    SessionWorker(args.socket, args.profile_root, broker_uid=args.broker_uid,
                  browser_uid=args.browser_uid, browser_gid=args.browser_gid,
                  require_profile_store_quota=args.require_profile_store_quota,
                  require_tabs_extension=args.require_tabs_extension or os.environ.get("FARSIDE_TABS_REQUIRED") == "1",
                  container_generation_file=args.container_generation_file).serve_forever()
