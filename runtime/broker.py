#!/usr/bin/env python3
"""Farside owner-scoped session broker (stdlib only, no Docker access)."""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import ipaddress
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from probe_contract import (
    WORKER_HEALTH_SOCKET_SUFFIX,
    WORKER_HEALTH_TIMEOUT_SECONDS,
    WORKER_RPC_TIMEOUT_SECONDS,
)

COOKIE_NAME = "farside_session"
TOKEN_RE = __import__("re").compile(r"^[a-f0-9]{64}$")
ACTIVE_STATES = ("creating", "ready", "disconnected", "reconnecting", "stopping", "cleanup_pending")
MAX_NAVIGATION_LENGTH = 2048
MAX_WORKER_RESPONSE = 256 * 1024
DEFAULT_SEARCH_URL = "https://www.google.com/search?q={query}"


def navigation_target(value: str, search_url: str = DEFAULT_SEARCH_URL) -> str:
    """Resolve an HTTP(S) destination or a search query; packet policy enforces public egress."""
    if not isinstance(value, str):
        raise BrokerError(422, "invalid_destination", "Enter an HTTP(S) address or search query")
    address = value.strip()
    if not address or len(address) > MAX_NAVIGATION_LENGTH or any(ord(char) < 32 or ord(char) == 127 for char in address):
        raise BrokerError(422, "invalid_destination", "Enter an HTTP(S) address or search query")

    try:
        parsed = urlsplit(address if "://" in address else "")
    except ValueError as exc:
        raise BrokerError(422, "invalid_destination", "Only public HTTP(S) destinations are allowed") from exc
    if parsed.scheme:
        try:
            hostname, port = parsed.hostname, parsed.port
        except ValueError as exc:
            raise BrokerError(422, "invalid_destination", "Only public HTTP(S) destinations are allowed") from exc
        scheme = parsed.scheme.casefold()
        if scheme not in {"http", "https"} or not hostname or parsed.username is not None or parsed.password is not None:
            raise BrokerError(422, "invalid_destination", "Only public HTTP(S) destinations are allowed")
        if port is not None and port != (80 if scheme == "http" else 443):
            raise BrokerError(422, "invalid_destination", "Only standard HTTP(S) ports are allowed")
        hostname = hostname.rstrip(".").casefold()
        if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
            raise BrokerError(422, "invalid_destination", "Only public HTTP(S) destinations are allowed")
        try:
            literal = ipaddress.ip_address(hostname)
        except ValueError:
            literal = None
        if literal is not None and not literal.is_global:
            raise BrokerError(422, "invalid_destination", "Only public HTTP(S) destinations are allowed")
        return address

    if not any(char.isspace() for char in address) and "." in address:
        return navigation_target(f"https://{address}", search_url)

    if len(address) > 512 or "{query}" not in search_url or search_url.count("{query}") != 1:
        raise BrokerError(422, "invalid_destination", "Search is unavailable for this query")
    provider = search_url.replace("{query}", "query")
    try:
        provider_parts = urlsplit(provider)
        provider_port = provider_parts.port
    except ValueError as exc:
        raise BrokerError(503, "search_unavailable", "The configured search provider is unavailable") from exc
    if provider_parts.scheme != "https" or not provider_parts.hostname or provider_parts.username is not None or provider_parts.password is not None:
        raise BrokerError(503, "search_unavailable", "The configured search provider is unavailable")
    if provider_port not in {None, 443}:
        raise BrokerError(503, "search_unavailable", "The configured search provider is unavailable")
    target = navigation_target(search_url.replace("{query}", quote(address, safe="")), search_url)
    if len(target) > MAX_NAVIGATION_LENGTH:
        raise BrokerError(422, "invalid_destination", "Search query is too long")
    return target


class BrokerError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class WorkerClient:
    """Fixed RPC vocabulary over a local Unix socket; never accepts commands."""

    def __init__(self, socket_path: str, timeout: float = WORKER_RPC_TIMEOUT_SECONDS, server_uid: int = 0):
        self.socket_path, self.timeout, self.server_uid = socket_path, timeout, server_uid
        self.health_socket_path = socket_path + WORKER_HEALTH_SOCKET_SUFFIX

    def call(self, operation: str, **values: str) -> dict[str, Any]:
        import socket

        request = {"op": operation, **values}
        if operation not in {"health", "start", "stop", "status", "navigate", "browser_action", "tabs"} or set(values) - {"sessionId", "userId", "mode", "streamToken", "address", "action"}:
            raise BrokerError(500, "worker_contract", "Worker operation is invalid")
        wire = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(wire) > 4096:
            raise BrokerError(400, "worker_request", "Worker request is too large")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(
                    min(self.timeout, WORKER_HEALTH_TIMEOUT_SECONDS)
                    if operation == "health" else self.timeout
                )
                client.connect(self.health_socket_path if operation == "health" else self.socket_path)
                if not hasattr(socket, "SO_PEERCRED"):
                    raise OSError("peer credentials unavailable")
                _pid, peer_uid, _gid = __import__("struct").unpack(
                    "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, __import__("struct").calcsize("3i"))
                )
                if peer_uid != self.server_uid:
                    raise OSError("worker peer denied")
                client.sendall(wire)
                response = bytearray()
                while len(response) <= MAX_WORKER_RESPONSE and b"\n" not in response:
                    part = client.recv(min(8192, MAX_WORKER_RESPONSE + 1 - len(response)))
                    if not part:
                        break
                    response.extend(part)
                if len(response) > MAX_WORKER_RESPONSE:
                    raise ValueError("worker response is too large")
            result = json.loads(bytes(response).split(b"\n", 1)[0])
        except (OSError, ValueError, TimeoutError) as exc:
            raise BrokerError(503, "worker_unavailable", "Browser session worker is unavailable") from exc
        if not isinstance(result, dict) or not result.get("ok"):
            if request.get("op") == "start":
                detail = result.get("error") if isinstance(result, dict) else "invalid worker response"
                print(f"Browser worker rejected session start: {detail}", file=sys.stderr, flush=True)
            raise BrokerError(503, "worker_rejected", "Browser session worker rejected the operation")
        return result


class SessionBroker:
    def __init__(
        self,
        database: str,
        users_file: str,
        worker: WorkerClient,
        *,
        public_origin: str,
        cookie_secure: bool = True,
        session_minutes: int = 720,
        idle_minutes: int = 30,
        search_url: str = DEFAULT_SEARCH_URL,
        trusted_proxy_ip: str | None = None,
    ):
        self.database = database
        self.worker = worker
        self.public_origin = public_origin.rstrip("/")
        self.cookie_secure = cookie_secure
        self.session_seconds = max(300, min(43200, session_minutes * 60))
        self.idle_seconds = max(300, min(self.session_seconds, idle_minutes * 60))
        self.search_url = search_url
        self.trusted_proxy_ip = str(ipaddress.ip_address(trusted_proxy_ip)) if trusted_proxy_ip else None
        self.users = self._read_users(users_file)
        if not self.public_origin.startswith("https://") and cookie_secure:
            raise ValueError("secure session cookies require an HTTPS public origin")
        if not self.public_origin:
            raise ValueError("FARSIDE_PUBLIC_ORIGIN is required")
        if database != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
            os.chmod(Path(database).parent, 0o700)
        os.umask(0o077)
        self._db_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._initialize()
        if database != ":memory:" and Path(database).exists():
            os.chmod(database, 0o600)
        self.recover_after_restart()

    @staticmethod
    def _read_users(path: str) -> dict[str, dict[str, str]]:
        mode = Path(path).stat().st_mode & 0o777
        if mode & 0o077:
            raise ValueError("users file must be readable by its owner only")
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw or len(raw) > 32:
            raise ValueError("users file must contain 1 to 32 user records")
        result: dict[str, dict[str, str]] = {}
        for row in raw:
            if not isinstance(row, dict) or set(row) != {"username", "passwordHash"}:
                raise ValueError("each user record needs username and passwordHash")
            username, password_hash = row["username"], row["passwordHash"]
            if not isinstance(username, str) or not 1 <= len(username) <= 64 or username.strip() != username:
                raise ValueError("username is invalid")
            if username.casefold() in result or not isinstance(password_hash, str):
                raise ValueError("users file contains duplicate or invalid credentials")
            _validate_password_hash(password_hash)
            result[username.casefold()] = {"username": username, "passwordHash": password_hash}
        return result

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=3000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _initialize(self) -> None:
        with self._db_lock, self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS auth_sessions (
                  id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                  user_id TEXT NOT NULL, created REAL NOT NULL,
                  last_active REAL NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS browser_sessions (
                  id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                  auth_session_id TEXT NOT NULL REFERENCES auth_sessions(id) ON DELETE CASCADE,
                  mode TEXT NOT NULL, state TEXT NOT NULL,
                  desired_terminal TEXT NOT NULL DEFAULT 'stopped',
                  created REAL NOT NULL, last_active REAL NOT NULL, expires REAL NOT NULL
                );
                DROP INDEX IF EXISTS one_active_session;
                CREATE UNIQUE INDEX one_active_session
                  ON browser_sessions ((1))
                  WHERE state IN ('creating','ready','disconnected','reconnecting','stopping','cleanup_pending');
                CREATE TABLE IF NOT EXISTS login_attempts (
                  attempt_key TEXT PRIMARY KEY, failures INTEGER NOT NULL,
                  window_start REAL NOT NULL, blocked_until REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS csrf (
                  session_id TEXT PRIMARY KEY REFERENCES auth_sessions(id) ON DELETE CASCADE,
                  token TEXT NOT NULL, token_hash TEXT NOT NULL
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(browser_sessions)")}
            if "desired_terminal" not in columns:
                db.execute("ALTER TABLE browser_sessions ADD COLUMN desired_terminal TEXT NOT NULL DEFAULT 'stopped'")

    def _user_id(self, user: dict[str, str]) -> str:
        return hashlib.sha256(user["username"].casefold().encode("utf-8")).hexdigest()

    def recover_after_restart(self) -> None:
        with self._lifecycle_lock:
            self._recover_after_restart_locked()

    def _recover_after_restart_locked(self) -> None:
        """Keep capacity reserved until the worker confirms stale state is gone."""
        now = time.time()
        with self._db_lock, self._connect() as db:
            db.execute("UPDATE browser_sessions SET state='cleanup_pending',desired_terminal='failed' WHERE state IN ('creating','ready','disconnected','reconnecting')")
            db.execute("UPDATE auth_sessions SET expires=? WHERE expires>?", (now, now))
        self._finish_pending()

    def _lookup_session(self, token: str | None, *, touch: bool = True) -> sqlite3.Row | None:
        if not token or not TOKEN_RE.fullmatch(token):
            return None
        now = time.time()
        token_hash = hashlib.sha256(bytes.fromhex(token)).hexdigest()
        expired_id = None
        with self._db_lock, self._connect() as db:
            row = db.execute("SELECT * FROM auth_sessions WHERE token_hash=?", (token_hash,)).fetchone()
            if not row:
                return None
            if row["expires"] <= now or row["last_active"] + self.idle_seconds <= now:
                expired_id = row["id"]
            else:
                if touch:
                    db.execute("UPDATE auth_sessions SET last_active=? WHERE id=?", (now, row["id"]))
                    db.execute("UPDATE browser_sessions SET last_active=? WHERE auth_session_id=? AND state IN ('creating','ready','disconnected','reconnecting')", (now, row["id"]))
                    row = db.execute("SELECT * FROM auth_sessions WHERE id=?", (row["id"],)).fetchone()
                return row
        if expired_id:
            # Acquire the lifecycle lock before the database lock to preserve a
            # single lock order with start, stop, reconnect, and cleanup.
            with self._lifecycle_lock, self._db_lock, self._connect() as db:
                latest = db.execute("SELECT * FROM auth_sessions WHERE id=?", (expired_id,)).fetchone()
                if latest:
                    self._expire_auth_locked(db, latest, time.time())
        return None

    def _expire_auth_locked(self, db: sqlite3.Connection, row: sqlite3.Row, now: float) -> None:
        browser = db.execute("SELECT * FROM browser_sessions WHERE auth_session_id=? AND state IN ('creating','ready','disconnected','reconnecting')", (row["id"],)).fetchone()
        if browser:
            db.execute("UPDATE browser_sessions SET state='stopping',desired_terminal='expired' WHERE id=?", (browser["id"],))
            try:
                self.worker.call("stop", sessionId=browser["id"])
            except BrokerError:
                db.execute("UPDATE browser_sessions SET state='cleanup_pending',last_active=? WHERE id=?", (now, browser["id"]))
            else:
                db.execute("UPDATE browser_sessions SET state='expired',last_active=? WHERE id=?", (now, browser["id"]))
        db.execute("UPDATE auth_sessions SET expires=? WHERE id=?", (now, row["id"]))

    def _finish_pending(self) -> None:
        with self._db_lock, self._connect() as db:
            pending = db.execute("SELECT id,desired_terminal FROM browser_sessions WHERE state IN ('stopping','cleanup_pending')").fetchall()
        for row in pending:
            try:
                status = self.worker.call("status")
                if status.get("sessionId") == row["id"]:
                    self.worker.call("stop", sessionId=row["id"])
                elif status.get("sessionId") is not None:
                    continue
            except BrokerError:
                continue
            with self._db_lock, self._connect() as db:
                db.execute("UPDATE browser_sessions SET state=?,last_active=? WHERE id=? AND state IN ('stopping','cleanup_pending')",
                           (row["desired_terminal"], time.time(), row["id"]))

    def cleanup(self) -> None:
        with self._lifecycle_lock:
            self._cleanup_locked()

    def _cleanup_locked(self) -> None:
        now = time.time()
        with self._db_lock, self._connect() as db:
            expired = db.execute("SELECT * FROM auth_sessions WHERE expires<=? OR last_active+?<=?", (now, self.idle_seconds, now)).fetchall()
            for row in expired:
                self._expire_auth_locked(db, row, now)
            exp_browsers = db.execute("SELECT id FROM browser_sessions WHERE state IN ('creating','ready','disconnected','reconnecting') AND expires<=?", (now,)).fetchall()
            for row in exp_browsers:
                db.execute("UPDATE browser_sessions SET state='stopping',desired_terminal='expired' WHERE id=?", (row["id"],))
                try:
                    self.worker.call("stop", sessionId=row["id"])
                except BrokerError:
                    db.execute("UPDATE browser_sessions SET state='cleanup_pending',last_active=? WHERE id=?", (now, row["id"]))
                else:
                    db.execute("UPDATE browser_sessions SET state='expired',last_active=? WHERE id=?", (now, row["id"]))
            db.execute("UPDATE browser_sessions SET state='cleanup_pending' WHERE state='stopping'")
            db.execute("DELETE FROM browser_sessions WHERE expires<? AND state NOT IN ('stopping','cleanup_pending')", (now - 86400,))
            db.execute("DELETE FROM auth_sessions WHERE expires<? AND id NOT IN (SELECT auth_session_id FROM browser_sessions WHERE state IN ('stopping','cleanup_pending'))", (now - 86400,))
            db.execute("DELETE FROM login_attempts WHERE window_start<? AND blocked_until<?", (now - 86400, now))
        self._finish_pending()

    def login(self, username: str, password: str, peer: str) -> tuple[str, str, int]:
        now = time.time()
        normalized_username = username.casefold() if isinstance(username, str) else ""
        user = self.users.get(normalized_username)
        # Rate-limit by the actual client address, never by account existence.
        # This both bounds storage and makes blocked responses indistinguishable
        # for configured and unknown usernames.
        attempt_key = hashlib.sha256(peer.encode()).hexdigest()
        with self._db_lock, self._connect() as db:
            attempt = db.execute("SELECT * FROM login_attempts WHERE attempt_key=?", (attempt_key,)).fetchone()
            if attempt and attempt["blocked_until"] > now:
                raise BrokerError(429, "login_rate_limited", "Too many sign-in attempts")
        if not user or not _verify_password(user["passwordHash"], password):
            with self._db_lock, self._connect() as db:
                attempt = db.execute("SELECT * FROM login_attempts WHERE attempt_key=?", (attempt_key,)).fetchone()
                failures = (attempt["failures"] if attempt and now - attempt["window_start"] < 300 else 0) + 1
                blocked_until = now + 300 if failures >= 5 else 0
                db.execute(
                    "INSERT INTO login_attempts VALUES (?,?,?,?) ON CONFLICT(attempt_key) DO UPDATE SET failures=excluded.failures,window_start=excluded.window_start,blocked_until=excluded.blocked_until",
                    (attempt_key, failures, now, blocked_until),
                )
            raise BrokerError(401, "invalid_credentials", "Username or password is incorrect")
        with self._db_lock, self._connect() as db:
            db.execute("DELETE FROM login_attempts WHERE attempt_key=?", (attempt_key,))
        token = secrets.token_hex(32)
        csrf = secrets.token_urlsafe(32)
        now = time.time()
        expiry = now + self.session_seconds
        session_id = secrets.token_hex(16)
        token_hash = hashlib.sha256(bytes.fromhex(token)).hexdigest()
        with self._db_lock, self._connect() as db:
            db.execute(
                "INSERT INTO auth_sessions VALUES (?,?,?,?,?,?)",
                (session_id, token_hash, self._user_id(user), now, now, expiry),
            )
            db.execute("INSERT INTO csrf VALUES (?,?,?)", (session_id, "", hashlib.sha256(csrf.encode()).hexdigest()))
        return token, csrf, int(expiry - now)

    def authenticate(self, token: str | None, *, touch: bool = True) -> sqlite3.Row:
        row = self._lookup_session(token, touch=touch)
        if not row:
            raise BrokerError(401, "authentication_required", "Sign in to continue")
        return row

    def verify_csrf(self, row: sqlite3.Row, supplied: str | None) -> None:
        if not supplied or not hmac.compare_digest(
            hashlib.sha256(supplied.encode()).hexdigest(), self._csrf_hash(row["id"])
        ):
            raise BrokerError(403, "csrf_denied", "Request verification failed")

    def _csrf_hash(self, session_id: str) -> str:
        with self._db_lock, self._connect() as db:
            row = db.execute("SELECT token_hash FROM csrf WHERE session_id=?", (session_id,)).fetchone()
        return row["token_hash"] if row else "0" * 64

    def csrf_token(self, session_id: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._db_lock, self._connect() as db:
            db.execute("UPDATE csrf SET token_hash=? WHERE session_id=?", (hashlib.sha256(token.encode()).hexdigest(), session_id))
            row = db.execute("SELECT session_id FROM csrf WHERE session_id=?", (session_id,)).fetchone()
        return token if row else ""

    def current_session(self, owner: str, auth_session_id: str) -> dict[str, Any] | None:
        # Serialize the worker observation with start/stop/reconnect so an idle
        # status cannot race a newly inserted `creating` row and orphan a live
        # Firefox process behind terminal database state.
        with self._lifecycle_lock:
            worker_status = self.worker.call("status")
            worker_session_id = worker_status.get("sessionId")
            with self._db_lock, self._connect() as db:
                failed_session_id = worker_status.get("failedSessionId")
                if isinstance(failed_session_id, str):
                    db.execute("UPDATE browser_sessions SET state='failed',desired_terminal='failed',last_active=? WHERE id=? AND state IN ('creating','ready','disconnected','reconnecting')",
                               (time.time(), failed_session_id))
                if worker_session_id is None:
                    # The worker is authoritative and supports only one global
                    # lease; after a worker-only restart no failed ID may remain.
                    db.execute("UPDATE browser_sessions SET state='failed',desired_terminal='failed',last_active=? WHERE state IN ('creating','ready','disconnected','reconnecting')",
                               (time.time(),))
                row = db.execute(
                    "SELECT id,mode,state,created,expires FROM browser_sessions WHERE user_id=? AND auth_session_id=? AND state IN ('creating','ready','disconnected','reconnecting')",
                    (owner, auth_session_id),
                ).fetchone()
            if not row:
                return None
            if worker_session_id != row["id"]:
                if worker_session_id is not None:
                    raise BrokerError(503, "session_state_mismatch", "Browser session state is being recovered")
                return None
            stream_token = worker_status.get("streamToken")
            if not isinstance(stream_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", stream_token):
                raise BrokerError(503, "stream_unavailable", "Browser stream authorization is being recovered")
            return {"id": row["id"], "mode": row["mode"], "state": row["state"], "createdAt": _iso(row["created"]), "expiresAt": _iso(row["expires"]), "streamToken": stream_token}

    def start_session(self, user: sqlite3.Row, mode: str) -> dict[str, Any]:
        with self._lifecycle_lock:
            return self._start_session_locked(user, mode)

    def navigate_session(self, user: sqlite3.Row, address: str) -> dict[str, Any]:
        with self._lifecycle_lock:
            target = navigation_target(address, self.search_url)
            now = time.time()
            with self._db_lock, self._connect() as db:
                current_user = db.execute(
                    "SELECT * FROM auth_sessions WHERE id=? AND expires>? AND last_active+?>?",
                    (user["id"], now, self.idle_seconds, now),
                ).fetchone()
                if not current_user:
                    raise BrokerError(401, "authentication_required", "Sign in to continue")
            current = self.current_session(current_user["user_id"], current_user["id"])
            if not current:
                raise BrokerError(409, "session_unavailable", "Start a browser session before navigating")
            if current["state"] != "ready":
                raise BrokerError(409, "session_unavailable", "The browser session is not ready")
            self.worker.call("navigate", sessionId=current["id"], address=target)
            with self._db_lock, self._connect() as db:
                db.execute("UPDATE auth_sessions SET last_active=? WHERE id=?", (now, current_user["id"]))
            return {"navigated": True, "address": target}

    def browser_action(self, user: sqlite3.Row, action: str) -> dict[str, Any]:
        if not isinstance(action, str) or action not in {
            "back", "forward", "reload", "stop-loading", "new-tab", "close-tab", "history", "bookmarks", "bookmark-page",
        }:
            raise BrokerError(422, "invalid_action", "Choose a supported browser action")
        with self._lifecycle_lock:
            now = time.time()
            with self._db_lock, self._connect() as db:
                current_user = db.execute(
                    "SELECT * FROM auth_sessions WHERE id=? AND expires>? AND last_active+?>?",
                    (user["id"], now, self.idle_seconds, now),
                ).fetchone()
                if not current_user:
                    raise BrokerError(401, "authentication_required", "Sign in to continue")
            current = self.current_session(current_user["user_id"], current_user["id"])
            if not current or current["state"] != "ready":
                raise BrokerError(409, "session_unavailable", "A ready browser session is required")
            self.worker.call("browser_action", sessionId=current["id"], action=action)
            with self._db_lock, self._connect() as db:
                db.execute("UPDATE auth_sessions SET last_active=? WHERE id=?", (now, current_user["id"]))
            return {"performed": True, "action": action}

    def tab_state(self, user: sqlite3.Row) -> dict[str, Any]:
        with self._lifecycle_lock:
            current = self.current_session(user["user_id"], user["id"])
            if not current or current["state"] != "ready":
                raise BrokerError(409, "session_unavailable", "A ready browser session is required")
            result = self.worker.call("tabs", sessionId=current["id"])
            tabs, fresh, observed_at = result.get("tabs"), result.get("fresh"), result.get("observedAt")
            if not isinstance(tabs, list) or not isinstance(fresh, bool):
                raise BrokerError(503, "tab_state_unavailable", "Firefox tab state is unavailable")
            if observed_at is not None and (isinstance(observed_at, bool) or not isinstance(observed_at, (int, float))):
                raise BrokerError(503, "tab_state_unavailable", "Firefox tab state is invalid")
            private = current.get("mode") == "private"
            history = result.get("history", [])
            bookmarks = result.get("bookmarks", [])
            history_supported = result.get("historySupported", False)
            bookmarks_supported = result.get("bookmarksSupported", False)
            history_fresh = result.get("historyFresh", False)
            bookmarks_fresh = result.get("bookmarksFresh", False)
            library_fresh = result.get("libraryFresh", False)
            if (not isinstance(history, list) or len(history) > 30 or not isinstance(bookmarks, list) or len(bookmarks) > 50
                    or type(history_supported) is not bool or type(bookmarks_supported) is not bool
                    or type(history_fresh) is not bool or type(bookmarks_fresh) is not bool or type(library_fresh) is not bool):
                raise BrokerError(503, "tab_state_unavailable", "Firefox library state is invalid")
            expected_library_fresh = (history_supported or bookmarks_supported) and \
                (not history_supported or history_fresh) and (not bookmarks_supported or bookmarks_fresh)
            if library_fresh != expected_library_fresh:
                raise BrokerError(503, "tab_state_unavailable", "Firefox library freshness is invalid")
            return {
                "tabs": tabs,
                "fresh": fresh,
                "observedAt": _iso(observed_at) if observed_at else None,
                "history": [] if private else history,
                "bookmarks": [] if private else bookmarks,
                "historySupported": False if private else history_supported,
                "bookmarksSupported": False if private else bookmarks_supported,
                "historyFresh": False if private else history_fresh and fresh,
                "bookmarksFresh": False if private else bookmarks_fresh and fresh,
                "libraryFresh": False if private else library_fresh and fresh,
                "librarySuppressed": private,
            }

    def _start_session_locked(self, user: sqlite3.Row, mode: str) -> dict[str, Any]:
        if mode not in {"persistent", "private"}:
            raise BrokerError(422, "invalid_mode", "Choose a supported profile mode")
        now = time.time()
        # HTTP authentication happens before this lifecycle lock. Logout or
        # expiry may win the lock in between, so the detached row returned by
        # authenticate() cannot authorize a browser launch by itself.
        with self._db_lock, self._connect() as db:
            current_user = db.execute(
                "SELECT * FROM auth_sessions WHERE id=? AND expires>? AND last_active+?>?",
                (user["id"], now, self.idle_seconds, now),
            ).fetchone()
            if not current_user:
                raise BrokerError(401, "authentication_required", "Sign in to continue")
            db.execute("UPDATE auth_sessions SET last_active=? WHERE id=?", (now, user["id"]))
            current_user = db.execute("SELECT * FROM auth_sessions WHERE id=?", (user["id"],)).fetchone()
        user = current_user
        existing = self.current_session(user["user_id"], user["id"])
        if existing:
            if existing["mode"] == mode and existing["state"] == "ready":
                return existing
            raise BrokerError(409, "session_exists", "End the current session before changing its profile mode")
        session_id = secrets.token_hex(16)
        stream_token = secrets.token_urlsafe(32)
        with self._db_lock, self._connect() as db:
            try:
                db.execute(
                    "INSERT INTO browser_sessions(id,user_id,auth_session_id,mode,state,created,last_active,expires) VALUES (?,?,?,?,?,?,?,?)",
                    (session_id, user["user_id"], user["id"], mode, "creating", now, now, min(user["expires"], now + self.session_seconds)),
                )
            except sqlite3.IntegrityError as exc:
                raise BrokerError(409, "capacity", "Another browser session is active") from exc
        try:
            self.worker.call("start", sessionId=session_id, userId=user["user_id"], mode=mode, streamToken=stream_token)
        except BrokerError:
            with self._db_lock, self._connect() as db:
                db.execute("UPDATE browser_sessions SET state='cleanup_pending',desired_terminal='failed' WHERE id=?", (session_id,))
            self._finish_pending()
            raise
        with self._db_lock, self._connect() as db:
            db.execute("UPDATE browser_sessions SET state='ready' WHERE id=? AND state='creating'", (session_id,))
            row = db.execute("SELECT id,mode,state,created,expires FROM browser_sessions WHERE id=?", (session_id,)).fetchone()
        return {"id": row["id"], "mode": row["mode"], "state": row["state"], "createdAt": _iso(row["created"]), "expiresAt": _iso(row["expires"]), "streamToken": stream_token}

    def stop_session(self, user: sqlite3.Row) -> None:
        with self._lifecycle_lock:
            self._stop_session_locked(user)

    def _stop_session_locked(self, user: sqlite3.Row) -> None:
        failure: BrokerError | None = None
        with self._db_lock, self._connect() as db:
            row = db.execute("SELECT * FROM browser_sessions WHERE auth_session_id=? AND state IN ('creating','ready','disconnected','reconnecting')", (user["id"],)).fetchone()
            if not row:
                return
            db.execute("UPDATE browser_sessions SET state='stopping',desired_terminal='stopped' WHERE id=?", (row["id"],))
            try:
                self.worker.call("stop", sessionId=row["id"])
            except BrokerError as exc:
                db.execute("UPDATE browser_sessions SET state='cleanup_pending' WHERE id=?", (row["id"],))
                failure = exc
            else:
                db.execute("UPDATE browser_sessions SET state='stopped',last_active=? WHERE id=?", (time.time(), row["id"]))
        if failure:
            raise failure

    def revoke_auth_session(self, user: sqlite3.Row) -> None:
        with self._lifecycle_lock:
            # Authentication revocation must not depend on the worker being
            # reachable. stop_session records cleanup_pending on failure, so
            # the worker can be retried without keeping the user's credential
            # valid in the meantime.
            try:
                self.stop_session(user)
            except BrokerError:
                pass
            with self._db_lock, self._connect() as db:
                db.execute("UPDATE auth_sessions SET expires=? WHERE id=?", (time.time(), user["id"]))

    def reconnect_session(self, user: sqlite3.Row) -> dict[str, Any]:
        with self._lifecycle_lock:
            current = self.current_session(user["user_id"], user["id"])
            if not current:
                raise BrokerError(404, "session_not_found", "No active browser session")
            self.worker.call("start", sessionId=current["id"], userId=user["user_id"], mode=current["mode"], streamToken=current["streamToken"])
            return {**current, "state": "ready"}

    def authorize_engine(self, token: str | None) -> str | None:
        # Proxy authorization is a passive read for stream/assets requests.
        # Real browser input renews idle activity through /auth/activity.
        row = self._lookup_session(token, touch=False)
        current = self.current_session(row["user_id"], row["id"]) if row else None
        return current["streamToken"] if current and current["state"] == "ready" else None


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _verify_password(encoded: str, password: str) -> bool:
    try:
        scheme, n, r, p, salt_text, digest_text = encoded.split("$")
        if scheme != "scrypt":
            return False
        n_value, r_value, p_value = int(n), int(r), int(p)
        if n_value != 16384 or r_value != 8 or p_value != 1:
            return False
        salt = base64.b64decode(salt_text, validate=True)
        expected = base64.b64decode(digest_text, validate=True)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n_value, r=r_value, p=p_value, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, MemoryError):
        return False


def _validate_password_hash(encoded: str) -> None:
    try:
        scheme, n, r, p, salt_text, digest_text = encoded.split("$")
        salt = base64.b64decode(salt_text, validate=True)
        digest = base64.b64decode(digest_text, validate=True)
        if scheme != "scrypt" or (int(n), int(r), int(p)) != (16384, 8, 1) or len(salt) < 16 or len(digest) != 32:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ValueError("users file contains an invalid scrypt password hash") from exc


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


class BrokerHandler(http.server.BaseHTTPRequestHandler):
    server: "BrokerServer"

    def log_message(self, _format: str, *_args: Any) -> None:
        # Do not log paths, cookies, usernames, URLs, or request bodies.
        return

    def do_GET(self) -> None:
        try:
            path = urlsplit(self.path).path
            if path == "/healthz":
                # This endpoint is intentionally safe for unauthenticated,
                # frequent platform probes. `status` can retire a crashed
                # browser and delete its private profile, so use a side-effect
                # free worker ping and skip lifecycle cleanup here.
                self.server.broker.worker.call("health")
                return self._json(200, {"status": "ready"})
            self.server.broker.cleanup()
            if path == "/internal/authorize":
                return self._authorize()
            if path == "/api/v1/auth/session":
                row = self._auth()
                csrf = self.server.broker.csrf_token(row["id"])
                return self._json(200, {"authenticated": True, "csrfToken": csrf, "expiresAt": _iso(row["expires"])})
            if path == "/api/v1/sessions/current":
                # Status polling is observational. It must not keep an idle
                # account alive; explicit UI activity uses /auth/activity.
                row = self._auth(touch=False)
                return self._json(200, {"session": self.server.broker.current_session(row["user_id"], row["id"])})
            if path == "/api/v1/sessions/current/tabs":
                row = self._auth(touch=False)
                return self._json(200, self.server.broker.tab_state(row))
            self._json(404, {"error": {"code": "not_found", "message": "Resource not found"}})
        except BrokerError as exc:
            self._json(exc.status, {"error": {"code": exc.code, "message": exc.message}})
        except Exception:
            self._json(500, {"error": {"code": "internal_error", "message": "Request could not be completed"}})

    def do_POST(self) -> None:
        try:
            self.server.broker.cleanup()
            path = urlsplit(self.path).path
            body = self._body()
            if path == "/api/v1/auth/login":
                self._origin()
                username, password = body.get("username"), body.get("password")
                if not isinstance(username, str) or not isinstance(password, str):
                    raise BrokerError(422, "invalid_login", "Username and password are required")
                peer = self.client_address[0]
                if peer == self.server.broker.trusted_proxy_ip:
                    forwarded = self.headers.get("X-Forwarded-For", "")
                    try:
                        peer = str(ipaddress.ip_address(forwarded))
                    except ValueError:
                        pass
                token, csrf, max_age = self.server.broker.login(username, password, peer)
                cookie = f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
                if self.server.broker.cookie_secure:
                    cookie += "; Secure"
                return self._json(200, {"authenticated": True, "csrfToken": csrf, "expiresIn": max_age}, headers={"Set-Cookie": cookie})
            row = self._auth()
            self._origin()
            self.server.broker.verify_csrf(row, self.headers.get("X-CSRF-Token"))
            if path == "/api/v1/sessions":
                mode = body.get("mode", "persistent")
                return self._json(201, {"session": self.server.broker.start_session(row, mode)})
            if path == "/api/v1/sessions/current/navigate":
                address = body.get("address")
                result = self.server.broker.navigate_session(row, address)
                return self._json(200, result)
            if path == "/api/v1/sessions/current/browser-action":
                return self._json(200, self.server.broker.browser_action(row, body.get("action")))
            if path == "/api/v1/sessions/current/reconnect":
                current = self.server.broker.reconnect_session(row)
                return self._json(200, {"session": current})
            if path == "/api/v1/auth/activity":
                return self._json(204, {})
            if path == "/api/v1/auth/logout":
                self.server.broker.revoke_auth_session(row)
                cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                if self.server.broker.cookie_secure:
                    cookie += "; Secure"
                return self._json(200, {"authenticated": False}, headers={"Set-Cookie": cookie})
            self._json(404, {"error": {"code": "not_found", "message": "Resource not found"}})
        except BrokerError as exc:
            self._json(exc.status, {"error": {"code": exc.code, "message": exc.message}})
        except Exception:
            self._json(500, {"error": {"code": "internal_error", "message": "Request could not be completed"}})

    def do_DELETE(self) -> None:
        try:
            self.server.broker.cleanup()
            if urlsplit(self.path).path != "/api/v1/sessions/current":
                return self._json(404, {"error": {"code": "not_found", "message": "Resource not found"}})
            row = self._auth()
            self._origin()
            self.server.broker.verify_csrf(row, self.headers.get("X-CSRF-Token"))
            self.server.broker.stop_session(row)
            return self._json(200, {"session": None})
        except BrokerError as exc:
            self._json(exc.status, {"error": {"code": exc.code, "message": exc.message}})
        except Exception:
            self._json(500, {"error": {"code": "internal_error", "message": "Request could not be completed"}})

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise BrokerError(400, "invalid_body", "Request body is invalid") from exc
        if length < 0 or length > 8192:
            raise BrokerError(413, "body_too_large", "Request body is too large")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise BrokerError(400, "invalid_body", "Request body is invalid") from exc
        if not isinstance(body, dict):
            raise BrokerError(400, "invalid_body", "Request body is invalid")
        return body

    def _origin(self) -> None:
        if self.headers.get("Origin") != self.server.broker.public_origin:
            raise BrokerError(403, "origin_denied", "Request origin is not allowed")

    def _cookie(self) -> str | None:
        for segment in self.headers.get("Cookie", "").split(";"):
            name, separator, value = segment.strip().partition("=")
            if separator and name == COOKIE_NAME:
                return value
        return None

    def _auth(self, *, touch: bool = True) -> sqlite3.Row:
        return self.server.broker.authenticate(self._cookie(), touch=touch)

    def _authorize(self) -> None:
        stream_token = self.server.broker.authorize_engine(self._cookie())
        if not stream_token:
            return self._json(401, {"error": {"code": "authentication_required", "message": "Sign in and start a browser session"}})
        self._json(200, {"authorized": True}, headers={"X-Farside-Stream-Token": stream_token})

    def _json(self, status: int, value: dict[str, Any], *, headers: dict[str, str] | None = None) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if headers:
            for name, header_value in headers.items():
                self.send_header(name, header_value)
        self.end_headers()
        if status != 204:
            self.wfile.write(payload)


class BrokerServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], broker: SessionBroker):
        super().__init__(address, BrokerHandler)
        self.broker = broker


def _serve() -> None:
    users_file = os.environ["FARSIDE_USERS_FILE"]
    public_origin = os.environ["FARSIDE_PUBLIC_ORIGIN"]
    database = os.environ.get("FARSIDE_DATABASE", "/data/farside.sqlite3")
    cookie_secure = os.environ.get("FARSIDE_COOKIE_SECURE", "true").casefold() == "true"
    worker = WorkerClient(os.environ.get("FARSIDE_WORKER_SOCKET", "/run/farside/session.sock"))
    broker = SessionBroker(database, users_file, worker, public_origin=public_origin, cookie_secure=cookie_secure,
                           session_minutes=int(os.environ.get("FARSIDE_SESSION_MINUTES", "720")),
                           idle_minutes=int(os.environ.get("FARSIDE_IDLE_MINUTES", "30")),
                           search_url=os.environ.get("FARSIDE_SEARCH_URL") or DEFAULT_SEARCH_URL,
                           trusted_proxy_ip=os.environ.get("FARSIDE_TRUSTED_PROXY_IP", "172.30.0.3"))
    server = BrokerServer(("0.0.0.0", int(os.environ.get("FARSIDE_BROKER_PORT", "8001"))), broker)
    def cleanup_loop() -> None:
        while True:
            time.sleep(15)
            try:
                broker.cleanup()
            except Exception:
                pass
    threading.Thread(target=cleanup_loop, daemon=True).start()
    server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", choices=["serve", "hash-password"], default="serve")
    args = parser.parse_args()
    if args.command == "hash-password":
        password = getpass("Farside password: ")
        confirm = getpass("Repeat password: ")
        if not password or password != confirm:
            raise SystemExit("Passwords must match and cannot be empty")
        print(hash_password(password))
    else:
        _serve()
