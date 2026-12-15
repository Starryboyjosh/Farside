from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from broker import BrokerError, BrokerServer, SessionBroker, WorkerClient, hash_password, navigation_target
from session_worker import (
    UBLOCK_FILTER_CACHE_ENTRY_LIMIT,
    SessionWorker,
    UnsafeProcessIdentityError,
    WorkerError,
    apply_firefox_filesystem_sandbox,
    ublock_filter_cache_ready,
    wait_for_ublock_filter_cache,
)
from tabs_state import validate_tab_snapshot

TEST_STREAM_TOKEN = "A" * 43


class FakeWorker:
    def __init__(self):
        self.active = None
        self.fail_stop = False
        self.start_entered = None
        self.release_start = None
        self.failed_session_id = None
        self.navigations = []
        self.browser_actions = []
        self.tab_snapshot = {"tabs": [], "fresh": False, "observedAt": None, "history": [], "bookmarks": [],
                             "historySupported": False, "bookmarksSupported": False, "historyFresh": False,
                             "bookmarksFresh": False, "libraryFresh": False}

    def call(self, operation, **values):
        if operation == "health":
            return {"ready": True}
        if operation == "status":
            return {"ok": True, "sessionId": self.active["sessionId"] if self.active else None,
                    "streamToken": self.active.get("streamToken") if self.active else None,
                    "failedSessionId": self.failed_session_id}
        if operation == "start":
            if self.start_entered is not None:
                self.start_entered.set()
                self.release_start.wait(timeout=5)
            if self.active and self.active["sessionId"] != values["sessionId"]:
                raise BrokerError(503, "worker_rejected", "occupied")
            self.active = values
            self.failed_session_id = None
            return {"ok": True, "started": True}
        if operation == "stop":
            if self.fail_stop:
                raise BrokerError(503, "worker_unavailable", "unavailable")
            if self.active and self.active["sessionId"] != values["sessionId"]:
                raise BrokerError(503, "worker_rejected", "wrong owner")
            self.active = None
            return {"ok": True, "stopped": True}
        if operation == "navigate":
            if not self.active or self.active["sessionId"] != values["sessionId"]:
                raise BrokerError(503, "worker_rejected", "wrong owner")
            self.navigations.append(values)
            return {"ok": True, "navigated": True}
        if operation == "browser_action":
            if not self.active or self.active["sessionId"] != values["sessionId"]:
                raise BrokerError(503, "worker_rejected", "wrong owner")
            self.browser_actions.append(values)
            return {"ok": True, "performed": True, "action": values["action"]}
        if operation == "tabs":
            if not self.active or self.active["sessionId"] != values["sessionId"]:
                raise BrokerError(503, "worker_rejected", "wrong owner")
            return {"ok": True, **self.tab_snapshot}
        raise AssertionError(operation)


class BrokerHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        users = [
            {"username": "alice", "passwordHash": hash_password("correct horse battery")},
            {"username": "bob", "passwordHash": hash_password("blue dog window")},
        ]
        self.users_file = root / "users.json"
        self.users_file.write_text(json.dumps(users), encoding="utf-8")
        self.users_file.chmod(0o600)
        self.worker = FakeWorker()
        self.broker = SessionBroker(str(root / "state.db"), str(self.users_file), self.worker,
                                    public_origin="http://127.0.0.1", cookie_secure=False)
        self.server = BrokerServer(("127.0.0.1", 0), self.broker)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path, *, method="GET", body=None, cookie=None, csrf=None, origin=True, extra_headers=None):
        headers = {}
        if origin:
            headers["Origin"] = "http://127.0.0.1"
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-CSRF-Token"] = csrf
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=3)
            result = (response.status, response.headers, json.loads(response.read() or b"{}"))
            response.close()
            return result
        except urllib.error.HTTPError as exc:
            result = (exc.code, exc.headers, json.loads(exc.read() or b"{}"))
            exc.close()
            return result

    def login(self, username, password):
        status, headers, body = self.request("/api/v1/auth/login", method="POST", body={"username": username, "password": password})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";", 1)[0], body["csrfToken"]

    def test_two_users_cannot_read_or_attach_to_another_users_session(self):
        alice_cookie, alice_csrf = self.login("alice", "correct horse battery")
        status, _, alice_session = self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(status, 201)
        session_id = alice_session["session"]["id"]
        self.assertEqual(alice_session["session"]["state"], "ready")
        auth_status, auth_headers, _ = self.request("/internal/authorize", cookie=alice_cookie)
        self.assertEqual(auth_status, 200)
        self.assertEqual(auth_headers["X-Farside-Stream-Token"], alice_session["session"]["streamToken"])
        self.assertEqual(len(alice_session["session"]["streamToken"]), 43)

        bob_cookie, bob_csrf = self.login("bob", "blue dog window")
        self.assertIsNone(self.request("/api/v1/sessions/current", cookie=bob_cookie)[2]["session"])
        self.assertEqual(self.request("/internal/authorize", cookie=bob_cookie)[0], 401)
        status, _, body = self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"}, cookie=bob_cookie, csrf=bob_csrf)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "capacity")

        self.assertEqual(self.request("/api/v1/sessions/current", cookie=alice_cookie)[2]["session"]["id"], session_id)
        self.assertEqual(self.request("/api/v1/sessions/current", cookie=bob_cookie)[2]["session"], None)
        self.assertEqual(self.request("/api/v1/auth/logout", method="POST", body={}, cookie=alice_cookie, csrf=alice_csrf)[0], 200)
        self.assertIsNone(self.worker.active)
        self.assertEqual(self.request("/internal/authorize", cookie=alice_cookie)[0], 401)

    def test_navigation_requires_owner_session_and_rejects_private_destinations(self):
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "example.com"})[0], 401)
        alice_cookie, alice_csrf = self.login("alice", "correct horse battery")
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "example.com"}, cookie=alice_cookie, csrf=alice_csrf)[0], 409)
        self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "http://127.0.0.1/admin"}, cookie=alice_cookie, csrf=alice_csrf)[0], 422)
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "file:///etc/passwd"}, cookie=alice_cookie, csrf=alice_csrf)[0], 422)
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "https://example.com:8443"}, cookie=alice_cookie, csrf=alice_csrf)[0], 422)
        self.assertEqual(self.request("/api/v1/sessions/current/navigate", method="POST", body={"address": "http://[::1"}, cookie=alice_cookie, csrf=alice_csrf)[0], 422)

        status, _, result = self.request(
            "/api/v1/sessions/current/navigate", method="POST",
            body={"address": "family safe search"}, cookie=alice_cookie, csrf=alice_csrf,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["address"], "https://www.google.com/search?q=family%20safe%20search")
        self.assertEqual(self.worker.navigations[-1]["address"], result["address"])

        bob_cookie, bob_csrf = self.login("bob", "blue dog window")
        status, _, _ = self.request(
            "/api/v1/sessions/current/navigate", method="POST",
            body={"address": "https://example.org"}, cookie=bob_cookie, csrf=bob_csrf,
        )
        self.assertEqual(status, 409)
        self.assertEqual(len(self.worker.navigations), 1)

    def test_browser_navigation_actions_require_owner_and_csrf(self):
        self.assertEqual(self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": "close-tab"})[0], 401)
        alice_cookie, alice_csrf = self.login("alice", "correct horse battery")
        self.assertEqual(self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": "back"}, cookie=alice_cookie, csrf=alice_csrf)[0], 409)
        self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": "close-tab"}, cookie=alice_cookie)[0], 403)
        actions = ("back", "forward", "reload", "stop-loading", "new-tab", "close-tab", "history", "bookmarks", "bookmark-page")
        for action in actions:
            status, _, result = self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": action}, cookie=alice_cookie, csrf=alice_csrf)
            self.assertEqual(status, 200)
            self.assertEqual(result, {"performed": True, "action": action})
        self.assertEqual([item["action"] for item in self.worker.browser_actions], list(actions))
        status, _, _ = self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": "launch"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(status, 422)
        bob_cookie, bob_csrf = self.login("bob", "blue dog window")
        self.assertEqual(self.request("/api/v1/sessions/current/browser-action", method="POST", body={"action": "close-tab"}, cookie=bob_cookie, csrf=bob_csrf)[0], 409)
        self.assertEqual(len(self.worker.browser_actions), len(actions))

    def test_search_provider_must_be_public_https(self):
        for provider in (
            "http://search.example/?q={query}",
            "https://127.0.0.1/?q={query}",
            "https://search.example:8443/?q={query}",
            "https://[::1]/?q={query}",
        ):
            with self.subTest(provider=provider), self.assertRaises(BrokerError):
                navigation_target("some search", provider)

    def test_origin_csrf_expiry_and_http_logs_are_safe(self):
        self.assertEqual(self.request("/api/v1/auth/login", method="POST", body={"username": "alice", "password": "correct horse battery"}, origin=False)[0], 403)
        cookie, csrf = self.login("alice", "correct horse battery")
        self.assertEqual(self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf="wrong")[0], 403)
        refreshed_csrf = self.request("/api/v1/auth/session", cookie=cookie)[2]["csrfToken"]
        self.assertNotEqual(refreshed_csrf, csrf)
        self.assertEqual(self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)[0], 403)
        self.assertEqual(self.request("/api/v1/sessions", method="POST", body={"mode": "other"}, cookie=cookie, csrf=refreshed_csrf)[0], 422)

    def test_public_health_probe_does_not_run_cleanup_or_browser_status(self):
        with patch.object(self.broker, "cleanup") as cleanup, patch.object(
            self.worker, "call", wraps=self.worker.call
        ) as worker_call:
            status, headers, body = self.request("/healthz")

        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ready"})
        self.assertEqual(headers["Cache-Control"], "no-store")
        cleanup.assert_not_called()
        worker_call.assert_called_once_with("health")

    def test_each_browser_lease_receives_a_new_stream_token(self):
        cookie, csrf = self.login("alice", "correct horse battery")
        first = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)[2]["session"]
        self.assertRegex(first["streamToken"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(self.request("/api/v1/sessions/current", cookie=cookie)[2]["session"]["streamToken"], first["streamToken"])
        self.assertEqual(self.request("/api/v1/sessions/current", method="DELETE", cookie=cookie, csrf=csrf)[0], 200)

        second = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)[2]["session"]
        self.assertNotEqual(second["streamToken"], first["streamToken"])
        status, headers, _ = self.request("/internal/authorize", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Farside-Stream-Token"], second["streamToken"])

    def test_passive_session_status_poll_does_not_extend_owner_idle_timeout(self):
        cookie, csrf = self.login("alice", "correct horse battery")
        self.assertEqual(self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)[0], 201)
        observed_activity = time.time() - 60
        with self.broker._connect() as db:
            db.execute("UPDATE auth_sessions SET last_active=?", (observed_activity,))

        status, _, body = self.request("/api/v1/sessions/current", cookie=cookie)

        self.assertEqual(status, 200)
        self.assertIsNotNone(body["session"])
        self.assertEqual(self.request("/internal/authorize", cookie=cookie)[0], 200)
        with self.broker._connect() as db:
            actual_activity = db.execute("SELECT last_active FROM auth_sessions").fetchone()["last_active"]
        self.assertEqual(actual_activity, observed_activity)

    def test_private_session_is_stopped_after_owner_idle_timeout(self):
        cookie, csrf = self.login("alice", "correct horse battery")
        status, _, body = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)
        self.assertEqual(status, 201)
        session_id = body["session"]["id"]
        with self.broker._connect() as db:
            db.execute("UPDATE auth_sessions SET last_active=?", (0,))
        self.broker.cleanup()
        self.assertIsNone(self.worker.active)
        with self.broker._connect() as db:
            state = db.execute("SELECT state FROM browser_sessions WHERE id=?", (session_id,)).fetchone()["state"]
        self.assertEqual(state, "expired")



    def test_logout_cannot_overtake_a_start_and_leave_an_orphan_worker(self):
        cookie, _csrf = self.login("alice", "correct horse battery")
        token = cookie.partition("=")[2]
        auth = self.broker.authenticate(token)
        import threading
        self.worker.start_entered = threading.Event()
        self.worker.release_start = threading.Event()
        starter = threading.Thread(target=lambda: self.broker.start_session(auth, "private"))
        starter.start()
        self.assertTrue(self.worker.start_entered.wait(timeout=3))
        revoker = threading.Thread(target=lambda: self.broker.revoke_auth_session(auth))
        revoker.start()
        self.worker.release_start.set()
        starter.join(timeout=3); revoker.join(timeout=3)
        self.assertFalse(starter.is_alive())
        self.assertFalse(revoker.is_alive())
        self.assertIsNone(self.worker.active)
        with self.broker._connect() as db:
            state = db.execute("SELECT state FROM browser_sessions ORDER BY created DESC LIMIT 1").fetchone()["state"]
        self.assertEqual(state, "stopped")

    def test_logout_before_start_rejects_stale_authenticated_row(self):
        cookie, _csrf = self.login("alice", "correct horse battery")
        auth = self.broker.authenticate(cookie.partition("=")[2])
        self.broker.revoke_auth_session(auth)
        with self.assertRaises(BrokerError) as raised:
            self.broker.start_session(auth, "private")
        self.assertEqual(raised.exception.status, 401)
        self.assertIsNone(self.worker.active)
        with self.broker._connect() as db:
            count = db.execute("SELECT COUNT(*) FROM browser_sessions").fetchone()[0]
        self.assertEqual(count, 0)

    def test_worker_failure_holds_global_slot_until_retry_confirms_cleanup(self):
        cookie, csrf = self.login("alice", "correct horse battery")
        status, _, body = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=cookie, csrf=csrf)
        self.assertEqual(status, 201)
        session_id = body["session"]["id"]
        self.worker.fail_stop = True
        status, headers, _ = self.request("/api/v1/auth/logout", method="POST", body={}, cookie=cookie, csrf=csrf)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.request("/internal/authorize", cookie=cookie)[0], 401)
        with self.broker._connect() as db:
            state = db.execute("SELECT state FROM browser_sessions WHERE id=?", (session_id,)).fetchone()["state"]
        self.assertEqual(state, "cleanup_pending")
        self.assertIsNotNone(self.worker.active)
        self.worker.fail_stop = False
        self.broker.cleanup()
        with self.broker._connect() as db:
            state = db.execute("SELECT state FROM browser_sessions WHERE id=?", (session_id,)).fetchone()["state"]
        self.assertEqual(state, "stopped")
        self.assertIsNone(self.worker.active)
        self.assertEqual(self.request("/internal/authorize", cookie=cookie)[0], 401)

    def test_worker_health_rpc_uses_the_dedicated_health_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(
                str(root / "session.sock"), str(root / "profiles"),
                broker_uid=os.getuid(), stop_firefox=lambda _pid=None: None,
                restart_stream=lambda **_kwargs: None, manage_ownership=False,
            )
            health_path = root / "session.sock.health"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(health_path))
            listener.listen(2)

            def serve_health_requests():
                for _ in range(2):
                    connection, _ = listener.accept()
                    with connection:
                        worker._serve_connection(connection, health_only=True)

            health_thread = threading.Thread(target=serve_health_requests, daemon=True)
            health_thread.start()
            result = WorkerClient(
                str(root / "session.sock"), timeout=5, server_uid=os.getuid(),
            ).call("health")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as invalid_client:
                invalid_client.connect(str(health_path))
                invalid_client.sendall(b'{"op":"status"}\n')
                rejected = json.loads(invalid_client.recv(1024))
            health_thread.join(timeout=2)
            listener.close()
            self.assertFalse(health_thread.is_alive())
            self.assertTrue(result["ready"])
            self.assertFalse(rejected["ok"])

    def test_unknown_login_names_share_a_bounded_throttle_record(self):
        for index in range(1000):
            with self.assertRaises(BrokerError) as raised:
                self.broker.login(f"not-a-user-{index}", "invalid", "127.0.0.9")
            self.assertEqual(raised.exception.status, 401 if index < 5 else 429)
        with self.broker._connect() as db:
            count = db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0]
        self.assertEqual(count, 1)

    def test_login_throttle_uses_proxy_overwritten_client_address(self):
        self.broker.trusted_proxy_ip = "127.0.0.1"
        client = "198.51.100.21"
        for index in range(5):
            status, _, _ = self.request(
                "/api/v1/auth/login", method="POST",
                body={"username": f"unknown-{index}", "password": "invalid"},
                extra_headers={"X-Forwarded-For": client},
            )
            self.assertEqual(status, 401)
        blocked, _, _ = self.request(
            "/api/v1/auth/login", method="POST",
            body={"username": "alice", "password": "wrong"},
            extra_headers={"X-Forwarded-For": client},
        )
        self.assertEqual(blocked, 429)
        other_client, _, _ = self.request(
            "/api/v1/auth/login", method="POST",
            body={"username": "alice", "password": "correct horse battery"},
            extra_headers={"X-Forwarded-For": "198.51.100.22"},
        )
        self.assertEqual(other_client, 200)

    def test_login_throttle_does_not_depend_on_account_existence(self):
        peer = "198.51.100.17"
        for index in range(5):
            with self.assertRaises(BrokerError) as raised:
                self.broker.login(f"not-a-user-{index}", "invalid", peer)
            self.assertEqual(raised.exception.status, 401)
        with self.assertRaises(BrokerError) as known:
            self.broker.login("alice", "incorrect password", peer)
        self.assertEqual(known.exception.status, 429)
        with self.assertRaises(BrokerError) as unknown:
            self.broker.login("another-unknown", "invalid", peer)
        self.assertEqual(unknown.exception.status, known.exception.status)
        with self.broker._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0], 1)

    def test_tab_state_api_is_authenticated_owner_scoped_and_uncached(self):
        alice_cookie, alice_csrf = self.login("alice", "correct horse battery")
        bob_cookie, _ = self.login("bob", "blue dog window")
        status, _, started = self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"},
                                          cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(status, 201)
        self.worker.tab_snapshot = {
            "tabs": [{"id": 11, "windowId": 1, "index": 0, "active": True,
                      "title": "Private query", "url": "https://example.org/?token=secret"}],
            "fresh": True,
            "observedAt": time.time(),
            "history": [{"title": "Visited", "url": "https://example.org/", "lastVisitTime": 1}],
            "bookmarks": [{"title": "Saved", "url": "https://example.net/"}],
            "historySupported": True,
            "bookmarksSupported": True,
            "historyFresh": True,
            "bookmarksFresh": True,
            "libraryFresh": True,
        }

        status, headers, body = self.request("/api/v1/sessions/current/tabs", cookie=alice_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertTrue(body["fresh"])
        self.assertEqual(body["tabs"][0]["title"], "Private query")
        self.assertEqual(body["history"][0]["title"], "Visited")
        self.assertEqual(body["bookmarks"][0]["title"], "Saved")
        self.assertTrue(body["libraryFresh"])
        self.assertTrue(body["historyFresh"])
        self.assertTrue(body["bookmarksFresh"])
        self.assertEqual(self.worker.active["sessionId"], started["session"]["id"])

        status, _, _ = self.request("/api/v1/sessions/current/tabs")
        self.assertEqual(status, 401)
        status, _, _ = self.request("/api/v1/sessions/current/tabs", cookie=bob_cookie)
        self.assertEqual(status, 409)

        self.request("/api/v1/sessions/current", method="DELETE", cookie=alice_cookie, csrf=alice_csrf)
        status, _, _ = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(status, 201)
        status, _, private_body = self.request("/api/v1/sessions/current/tabs", cookie=alice_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(private_body["librarySuppressed"])
        self.assertEqual(private_body["history"], [])
        self.assertEqual(private_body["bookmarks"], [])

    def test_tab_state_requires_a_ready_session(self):
        cookie, _ = self.login("alice", "correct horse battery")
        status, _, _ = self.request("/api/v1/sessions/current/tabs", cookie=cookie)
        self.assertEqual(status, 409)

    def test_browser_process_loss_reconciles_broker_and_releases_capacity(self):
        alice_cookie, alice_csrf = self.login("alice", "correct horse battery")
        status, _, body = self.request("/api/v1/sessions", method="POST", body={"mode": "private"}, cookie=alice_cookie, csrf=alice_csrf)
        self.assertEqual(status, 201)
        session_id = body["session"]["id"]

        # Model an unexpected worker/browser exit without an explicit logout.
        self.worker.active = None
        # A worker-only restart can lose the failed session ID; another owner
        # must reconcile the confirmed globally idle worker before starting.
        bob_cookie, bob_csrf = self.login("bob", "blue dog window")
        status, _, body = self.request("/api/v1/sessions", method="POST", body={"mode": "persistent"}, cookie=bob_cookie, csrf=bob_csrf)
        self.assertEqual(status, 201, body)
        self.assertIsNone(self.request("/api/v1/sessions/current", cookie=alice_cookie)[2]["session"])
        with self.broker._connect() as db:
            state = db.execute("SELECT state FROM browser_sessions WHERE id=?", (session_id,)).fetchone()["state"]
        self.assertEqual(state, "failed")

    def test_database_is_private_and_csrf_secret_is_not_stored(self):
        self.login("alice", "correct horse battery")
        database = Path(self.broker.database)
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)
        with self.broker._connect() as db:
            csrf_row = db.execute("SELECT token FROM csrf").fetchone()
        self.assertEqual(csrf_row["token"], "")


class WorkerTests(unittest.TestCase):
    def setUp(self):
        live_token_file = patch.dict(os.environ, {"FARSIDE_SELKIES_LIVE_TOKEN_FILE": "1"})
        live_token_file.start()
        self.addCleanup(live_token_file.stop)

        # Production recovery scans its private container PID namespace.
        # Unit tests must not discover or signal a real UID 911 host process.
        iterdir = Path.iterdir

        def isolated_iterdir(path):
            if path == Path("/proc"):
                return iter(())
            return iterdir(path)

        self.enterContext(patch.object(Path, "iterdir", isolated_iterdir))

    def test_required_tabs_extension_blocks_readiness_until_first_fresh_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   require_tabs_extension=True, manage_ownership=False,
                                   process_alive=lambda _pid: True)
            worker.tab_state_bridge = type("Bridge", (), {
                "state": lambda _self: {"tabs": [], "fresh": True, "observedAt": time.time()},
            })()
            worker._wait_for_tabs_extension(123, timeout=0.1)

    def test_required_tabs_extension_fails_closed_without_first_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   require_tabs_extension=True, manage_ownership=False,
                                   process_alive=lambda _pid: True)
            worker.tab_state_bridge = type("Bridge", (), {
                "state": lambda _self: {"tabs": [], "fresh": False, "observedAt": None},
            })()
            with self.assertRaisesRegex(WorkerError, "first snapshot"):
                worker._wait_for_tabs_extension(123, timeout=0)

    def test_worker_client_accepts_large_bounded_tab_snapshot_response(self):
        payload = json.dumps({"ok": True, "tabs": [{"title": "x" * 12000}]}).encode() + b"\n"

        class FakeSocket:
            def __init__(self):
                self.offset = 0

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def settimeout(self, _timeout):
                pass

            def connect(self, _path):
                pass

            def getsockopt(self, *_args):
                return struct.pack("3i", 1, os.getuid(), os.getgid())

            def sendall(self, _wire):
                pass

            def recv(self, size):
                chunk = payload[self.offset:self.offset + size]
                self.offset += len(chunk)
                return chunk

        with patch("socket.socket", return_value=FakeSocket()):
            result = WorkerClient("unused", server_uid=os.getuid()).call("tabs", sessionId="a" * 32)
        self.assertEqual(len(result["tabs"][0]["title"]), 12000)

    def test_worker_reply_keeps_a_maximum_multilingual_snapshot_inside_transport_limit(self):
        title = "Ж" * 128  # Exactly 256 UTF-8 bytes, the snapshot title bound.
        base_url = "https://example.org/"
        url = base_url + "x" * (1024 - len(base_url))
        tabs = [{"id": index + 1, "windowId": 1, "index": index, "active": index == 0,
                 "title": title, "url": url} for index in range(55)]
        message = {"type": "snapshot", "tabs": tabs,
                   "history": [{"title": title, "url": url, "lastVisitTime": index} for index in range(30)],
                   "bookmarks": [{"title": title, "url": url} for _ in range(50)],
                   "historySupported": True, "bookmarksSupported": True,
                   "historyFresh": True, "bookmarksFresh": True, "libraryFresh": True}
        state = validate_tab_snapshot(message)

        class CaptureConnection:
            payload = b""

            def sendall(self, data):
                self.payload = data

        connection = CaptureConnection()
        SessionWorker._reply(connection, state)
        self.assertLessEqual(len(connection.payload), 256 * 1024)
        self.assertIn("Ж".encode("utf-8"), connection.payload)
        self.assertNotIn(b"\\u0416", connection.payload)

    def test_worker_tab_state_is_fresh_read_only_and_session_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   manage_ownership=False, process_alive=lambda _pid: True)
            session_id = "a" * 32
            worker.active = {"sessionId": session_id, "firefoxPid": 123}
            worker.tab_state_bridge = type("Bridge", (), {
                "session_id": session_id,
                "state": lambda _self: {"tabs": [{"id": 7}], "fresh": True, "observedAt": 1.0},
            })()
            self.assertEqual(worker.handle({"op": "tabs", "sessionId": session_id}), {
                "tabs": [{"id": 7}], "fresh": True, "observedAt": 1.0, "sessionId": session_id,
            })
            with self.assertRaisesRegex(WorkerError, "session does not own"):
                worker.handle({"op": "tabs", "sessionId": "b" * 32})

    def test_worker_tab_state_reports_not_ready_until_extension_snapshot_arrives(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   manage_ownership=False, process_alive=lambda _pid: True)
            session_id = "a" * 32
            worker.active = {"sessionId": session_id, "firefoxPid": 123}
            self.assertEqual(worker.handle({"op": "tabs", "sessionId": session_id}), {
                "tabs": [], "fresh": False, "observedAt": None, "sessionId": session_id,
            })

    def test_worker_navigation_is_limited_to_its_live_session_and_public_http(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(
                str(Path(directory) / "worker.sock"), str(Path(directory) / "profiles"),
                manage_ownership=False, process_alive=lambda _pid: True,
            )
            session_id = "a" * 32
            worker.active = {"sessionId": session_id, "firefoxPid": 123}
            with patch.object(worker, "_navigate_firefox") as navigate:
                result = worker.handle({"op": "navigate", "sessionId": session_id, "address": "https://example.com"})
            self.assertEqual(result["sessionId"], session_id)
            navigate.assert_called_once_with("https://example.com")
            with self.assertRaisesRegex(WorkerError, "session does not own"):
                worker.handle({"op": "navigate", "sessionId": "b" * 32, "address": "https://example.com"})
            with self.assertRaisesRegex(WorkerError, "private navigation"):
                worker.handle({"op": "navigate", "sessionId": session_id, "address": "http://10.0.0.2"})
            navigate.assert_called_once()

    def test_worker_navigation_rpc_accepts_address_field(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   broker_uid=os.getuid(), manage_ownership=False)
            captured = []
            worker.handle = lambda request: captured.append(request) or {"navigated": True}
            server, client = __import__("socket").socketpair()
            try:
                server.settimeout(2)
                for request in (
                    {"op": "navigate", "sessionId": "a" * 32, "address": "https://example.com"},
                    {"op": "browser_action", "sessionId": "a" * 32, "action": "back"},
                ):
                    client.sendall(json.dumps(request).encode() + b"\n")
                    worker._serve_connection(server)
                    self.assertEqual(json.loads(client.recv(1024)), {"ok": True, "navigated": True})
                self.assertEqual(captured[0]["address"], "https://example.com")
                self.assertEqual(captured[1]["action"], "back")
            finally:
                server.close()
                client.close()

    def test_worker_navigation_input_failure_is_a_bounded_worker_error(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   broker_uid=os.getuid(), process_alive=lambda _pid: True,
                                   manage_ownership=False)
            worker.active = {"sessionId": "a" * 32, "firefoxPid": 123}
            with patch.object(worker, "_navigate_firefox", side_effect=subprocess.TimeoutExpired("xdotool", 10)):
                with self.assertRaisesRegex(WorkerError, "navigation input failed"):
                    worker.handle({"op": "navigate", "sessionId": "a" * 32, "address": "https://example.com"})

    def test_worker_browser_actions_are_fixed_and_session_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   broker_uid=os.getuid(), process_alive=lambda _pid: True,
                                   manage_ownership=False)
            session_id = "a" * 32
            worker.active = {"sessionId": session_id, "firefoxPid": 123}
            with patch("session_worker.subprocess.run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, stdout="1234\n")
                for action, shortcut in (("back", "alt+Left"), ("forward", "alt+Right"),
                                         ("reload", "ctrl+r"), ("new-tab", "ctrl+t"),
                                         ("stop-loading", "Escape"), ("close-tab", "ctrl+w"),
                                         ("history", "ctrl+h"), ("bookmarks", "ctrl+b"),
                                         ("bookmark-page", "ctrl+d")):
                    result = worker.handle({"op": "browser_action", "sessionId": session_id, "action": action})
                    self.assertEqual(result["action"], action)
                    self.assertEqual(run.call_args_list[-1].args[0][-1], shortcut)
            with self.assertRaisesRegex(WorkerError, "unsupported browser"):
                worker.handle({"op": "browser_action", "sessionId": session_id, "action": "open-devtools"})
            with self.assertRaisesRegex(WorkerError, "session does not own"):
                worker.handle({"op": "browser_action", "sessionId": "b" * 32, "action": "reload"})

    def test_worker_browser_actions_target_active_firefox_or_sorted_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   broker_uid=os.getuid(), process_alive=lambda _pid: True,
                                   manage_ownership=False)
            session_id = "a" * 32
            worker.active = {"sessionId": session_id, "firefoxPid": 123}

            def exercise(active_id, active_class, search_result, expected_window):
                calls = []

                def fake_run(args, **kwargs):
                    calls.append(args)
                    if args[1] == "getactivewindow":
                        output = active_id
                    elif args[1] == "getwindowclassname":
                        output = active_class
                    elif args[1] == "search":
                        output = search_result
                    else:
                        output = ""
                    return subprocess.CompletedProcess(args, 0, stdout=output)

                with patch("session_worker.subprocess.run", side_effect=fake_run):
                    worker.handle({"op": "browser_action", "sessionId": session_id, "action": "back"})
                self.assertIn(["/usr/bin/xdotool", "windowfocus", "--sync", expected_window], calls)
                self.assertEqual(calls[-1], ["/usr/bin/xdotool", "key", "--clearmodifiers", "alt+Left"])

            exercise("900", "Firefox", "", "900")
            exercise("100", "plasmashell", "300\n200\n", "200")

            calls = []

            def no_active_window(args, **kwargs):
                calls.append(args)
                if args[1] == "getactivewindow":
                    return subprocess.CompletedProcess(args, 1, stdout="")
                if args[1] == "search":
                    return subprocess.CompletedProcess(args, 0, stdout="410\n")
                return subprocess.CompletedProcess(args, 0, stdout="")

            with patch("session_worker.subprocess.run", side_effect=no_active_window):
                worker.handle({"op": "browser_action", "sessionId": session_id, "action": "new-tab"})
            self.assertIn(["/usr/bin/xdotool", "windowfocus", "--sync", "410"], calls)
            self.assertEqual(calls[-1], ["/usr/bin/xdotool", "key", "--clearmodifiers", "ctrl+t"])

    @staticmethod
    def make_ublock_ready_profile(profile: Path) -> Path:
        extension_uuid = "12345678-1234-4234-9234-123456789abc"
        (profile / "extensions.json").write_text(json.dumps({"addons": [{
            "id": "uBlock0@raymondhill.net", "active": True,
            "userDisabled": False, "signedState": 2,
        }]}))
        uuid_map = json.dumps(json.dumps({"uBlock0@raymondhill.net": extension_uuid}))
        (profile / "prefs.js").write_text(f'user_pref("extensions.webextensions.uuids", {uuid_map});\n')
        storage = profile / "storage/default" / f"moz-extension+++{extension_uuid}" / "idb"
        storage.mkdir(parents=True)
        (storage / "cache.sqlite").write_bytes(b"x" * (512 * 1024) + b"easylist")
        return storage

    def test_process_group_cleanup_rejects_reused_pid(self):
        with patch.object(SessionWorker, "_process_group_identity_matches", return_value=False), \
             patch("session_worker.os.killpg") as killpg:
            with self.assertRaisesRegex(WorkerError, "identity changed"):
                SessionWorker._kill_process_group(456, 100)
        self.assertFalse(any(args[1] != 0 for args, _ in killpg.call_args_list))

    def test_process_group_matcher_checks_leader_start_time_and_rejects_vanished_leader(self):
        def add_process(proc_root, pid, *, parent, group, session, start, uid=911, command="firefox"):
            proc = Path(proc_root) / str(pid)
            proc.mkdir()
            fields = ["S", str(parent), str(group), str(session)] + ["0"] * 15 + [str(start)]
            (proc / "stat").write_text(f"{pid} ({command}) " + " ".join(fields), encoding="utf-8")
            (proc / "status").write_text(f"Name:\t{command}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n", encoding="utf-8")
            (proc / "comm").write_text(command, encoding="utf-8")

        with tempfile.TemporaryDirectory() as proc_root, patch("session_worker.os.killpg"):
            add_process(proc_root, 456, parent=1, group=456, session=456, start=200)
            self.assertTrue(SessionWorker._process_group_identity_matches(456, 200, proc_root))
            self.assertFalse(SessionWorker._process_group_identity_matches(456, 100, proc_root))

        with tempfile.TemporaryDirectory() as proc_root, patch("session_worker.os.killpg"):
            # A surviving UID 911 member is insufficient once the persisted
            # leader is absent; it could belong to a reused numeric session.
            add_process(proc_root, 789, parent=1, group=456, session=456, start=300)
            self.assertFalse(SessionWorker._process_group_identity_matches(456, 200, proc_root))

    def test_process_group_cleanup_confirms_sigkill_termination(self):
        with patch.object(SessionWorker, "_process_group_identity_matches", return_value=True), \
             patch("session_worker.os.killpg") as killpg, \
             patch("session_worker.time.monotonic", side_effect=[0, 6, 6, 9, 9]), \
             patch("session_worker.time.sleep"):
            with self.assertRaisesRegex(WorkerError, "remained after SIGKILL"):
                SessionWorker._kill_process_group(456, 200)
        self.assertIn(call(456, signal.SIGKILL), killpg.call_args_list)

    def test_new_container_generation_purges_old_private_profile_without_signaling_stale_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generation_file = root / "container" / "generation"
            generation_file.parent.mkdir(mode=0o700)
            generation_file.write_text("b" * 32 + "\n", encoding="ascii")
            session_id = "f" * 32
            profile = root / "profiles" / "profiles" / "private" / session_id
            profile.mkdir(parents=True)
            active = {
                "sessionId": session_id, "userId": "a" * 64, "mode": "private",
                "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                "streamToken": TEST_STREAM_TOKEN, "containerGeneration": "a" * 32,
            }
            (root / "profiles" / "active.json").write_text(json.dumps(active), encoding="utf-8")
            with patch.object(SessionWorker, "_kill_process_group", side_effect=AssertionError("stale PID signaled")), \
                 patch.object(SessionWorker, "_stop_firefox", side_effect=AssertionError("stale browser scan")):
                worker = SessionWorker(
                    str(root / "worker.sock"), str(root / "profiles"),
                    restart_stream=lambda **_kwargs: None, manage_ownership=False,
                    container_generation_file=str(generation_file),
                )
            self.assertEqual(worker.container_generation, "b" * 32)
            self.assertFalse(profile.exists())
            self.assertFalse(worker.active_file.exists())

    def test_worker_only_restart_with_same_generation_retains_process_identity_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generation_file = root / "container" / "generation"
            generation_file.parent.mkdir(mode=0o700)
            generation_file.write_text("a" * 32 + "\n", encoding="ascii")
            profile = root / "profiles" / "profiles" / "private" / ("f" * 32)
            profile.mkdir(parents=True)
            active = {"sessionId": "f" * 32, "userId": "a" * 64, "mode": "private",
                      "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                      "containerGeneration": "a" * 32}
            (root / "profiles" / "active.json").write_text(json.dumps(active), encoding="utf-8")
            with patch.object(SessionWorker, "_kill_process_group") as kill_group, \
                 patch.object(SessionWorker, "_stop_firefox") as stop_firefox:
                worker = SessionWorker(
                    str(root / "worker.sock"), str(root / "profiles"),
                    restart_stream=lambda **_kwargs: None, manage_ownership=False,
                    container_generation_file=str(generation_file),
                )
            kill_group.assert_called_once_with(456, 100)
            stop_firefox.assert_called_once_with(None)
            self.assertEqual(worker.container_generation, "a" * 32)

    def test_private_profile_deletion_failure_keeps_active_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                stop_firefox=lambda _pid=None: None,
                restart_stream=lambda **_kwargs: None, manage_ownership=False,
            )
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {"sessionId": session_id, "userId": "a" * 64, "mode": "private",
                             "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                             "streamToken": TEST_STREAM_TOKEN}
            worker._write_active()

            with patch("session_worker.shutil.rmtree", side_effect=OSError("disk error")):
                with self.assertRaisesRegex(OSError, "disk error"):
                    worker.handle({"op": "stop", "sessionId": session_id})

            self.assertEqual(worker.active["sessionId"], session_id)
            self.assertTrue(worker.active_file.exists())
            self.assertTrue(profile.is_dir())

    def test_container_halt_failure_keeps_worker_drained_and_profile_reserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recycles = []

            def fail_halt():
                recycles.append(True)
                raise RuntimeError("halt unavailable")

            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                restart_stream=lambda **_kwargs: None, manage_ownership=False,
                container_generation_file=str(root / "generation"),
                recycle_container=fail_halt,
            )
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {"sessionId": session_id, "userId": "a" * 64, "mode": "private",
                             "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                             "streamToken": TEST_STREAM_TOKEN}
            worker._write_active()
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)

            with patch.object(SessionWorker, "_kill_process_group",
                              side_effect=UnsafeProcessIdentityError("unverifiable")):
                with self.assertRaisesRegex(WorkerError, "recycle failed"):
                    worker._stop_session_firefox(worker.active)

            self.assertEqual(recycles, [True])
            self.assertTrue(worker.draining)
            self.assertEqual(worker.active["sessionId"], session_id)
            self.assertTrue(worker.active_file.exists())
            self.assertTrue(profile.is_dir())

    def test_unverifiable_process_group_requests_container_recycle_and_keeps_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generation_file = root / "container" / "generation"
            generation_file.parent.mkdir(mode=0o700)
            generation_file.write_text("a" * 32 + "\n", encoding="ascii")
            recycles = []
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                restart_stream=lambda **_kwargs: None, manage_ownership=False,
                container_generation_file=str(generation_file),
                recycle_container=lambda: recycles.append(True),
            )
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {
                "sessionId": session_id, "userId": "a" * 64, "mode": "private",
                "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                "streamToken": TEST_STREAM_TOKEN, "containerGeneration": "a" * 32,
            }
            worker._write_active()
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)
            worker.process_alive = lambda _pid: False
            with patch.object(SessionWorker, "_process_group_identity_matches", return_value=False), \
                 patch("session_worker.os.killpg"):
                with self.assertRaisesRegex(WorkerError, "container recycle requested"):
                    worker.handle({"op": "status"})
            self.assertEqual(recycles, [True])
            self.assertTrue(worker.draining)
            self.assertTrue(profile.is_dir())
            self.assertEqual(worker.active["sessionId"], session_id)
            self.assertEqual(json.loads(worker.stream_tokens_file.read_text()), {})

    def test_crashed_firefox_recycles_container_when_stream_revocation_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generation_file = root / "container" / "generation"
            generation_file.parent.mkdir(mode=0o700)
            generation_file.write_text("a" * 32 + "\n", encoding="ascii")
            recycles = []
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                restart_stream=lambda **_kwargs: None,
                manage_ownership=False, container_generation_file=str(generation_file),
                recycle_container=lambda: recycles.append(True), live_token_table=False,
            )
            worker.restart_stream = lambda **_kwargs: (_ for _ in ()).throw(WorkerError("stream reset failed"))
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {"sessionId": session_id, "userId": "a" * 64, "mode": "private",
                             "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                             "streamToken": TEST_STREAM_TOKEN}
            worker._write_active()
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)
            worker.process_alive = lambda _pid: False

            with self.assertRaisesRegex(WorkerError, "container recycle requested"):
                worker.handle({"op": "status"})

            self.assertEqual(recycles, [True])
            self.assertTrue(worker.draining)
            self.assertTrue(profile.is_dir())
            self.assertEqual(worker.active["sessionId"], session_id)
            self.assertEqual(json.loads(worker.stream_tokens_file.read_text()), {})

    def test_live_firefox_recycles_container_when_stream_revocation_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recycles = []
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                restart_stream=lambda **_kwargs: None,
                manage_ownership=False, recycle_container=lambda: recycles.append(True),
                live_token_table=False,
            )
            worker.restart_stream = lambda **_kwargs: (_ for _ in ()).throw(WorkerError("stream reset failed"))
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {"sessionId": session_id, "userId": "a" * 64, "mode": "private",
                             "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                             "streamToken": TEST_STREAM_TOKEN}
            worker._write_active()
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)
            worker.process_alive = lambda _pid: True

            with self.assertRaisesRegex(WorkerError, "container recycle requested"):
                worker.handle({"op": "stop", "sessionId": session_id})

            self.assertEqual(recycles, [True])
            self.assertTrue(worker.draining)
            self.assertTrue(profile.is_dir())
            self.assertEqual(worker.active["sessionId"], session_id)

    def test_crash_recycle_and_new_generation_confirm_private_profile_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generation_file = root / "container" / "generation"
            generation_file.parent.mkdir(mode=0o700)
            generation_file.write_text("a" * 32 + "\n", encoding="ascii")
            recycles = []
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"),
                restart_stream=lambda **_kwargs: None, manage_ownership=False,
                container_generation_file=str(generation_file),
                recycle_container=lambda: recycles.append(True),
            )
            session_id = "f" * 32
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {
                "sessionId": session_id, "userId": "a" * 64, "mode": "private",
                "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                "streamToken": TEST_STREAM_TOKEN,
            }
            worker._write_active()
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)
            worker.process_alive = lambda _pid: False
            with patch.object(SessionWorker, "_process_group_identity_matches", return_value=False), \
                 patch("session_worker.os.killpg"):
                with self.assertRaisesRegex(WorkerError, "container recycle requested"):
                    worker.handle({"op": "status"})
            self.assertEqual(recycles, [True])
            self.assertTrue(profile.is_dir())

            # Model the s6 halt plus Docker restart: the old private PID
            # namespace is gone and container init creates a fresh local token.
            generation_file.write_text("b" * 32 + "\n", encoding="ascii")
            with patch.object(SessionWorker, "_kill_process_group", side_effect=AssertionError("old PID reused")), \
                 patch.object(SessionWorker, "_stop_firefox", side_effect=AssertionError("old namespace survived")):
                restarted = SessionWorker(
                    str(root / "worker.sock"), str(root / "profiles"),
                    restart_stream=lambda **_kwargs: None, manage_ownership=False,
                    container_generation_file=str(generation_file),
                )
            self.assertIsNone(restarted.active)
            self.assertFalse(profile.exists())
            self.assertFalse(restarted.active_file.exists())

    def test_process_identity_failure_keeps_session_and_profile_reserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resets = []
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles"),
                                   broker_uid=os.getuid(), stop_firefox=lambda _pid=None: None,
                                   restart_stream=lambda **kwargs: resets.append(kwargs),
                                   manage_ownership=False, live_token_table=False)
            resets.clear()
            worker.stop_firefox = worker._stop_firefox
            worker._uses_default_stop = True
            session_id = "f" * 32
            user_id = "a" * 64
            profile = worker.private_root / session_id
            profile.mkdir()
            worker.active = {"sessionId": session_id, "userId": user_id, "mode": "private",
                             "profile": str(profile), "firefoxPid": 456, "firefoxStartTime": 100,
                             "streamToken": TEST_STREAM_TOKEN}
            worker._write_stream_tokens_file(TEST_STREAM_TOKEN)
            with patch.object(SessionWorker, "_process_group_identity_matches", return_value=False), \
                 patch("session_worker.os.killpg"):
                with self.assertRaisesRegex(WorkerError, "identity changed"):
                    worker.handle({"op": "stop", "sessionId": session_id})
            self.assertEqual(worker.active["sessionId"], session_id)
            self.assertTrue(profile.is_dir())
            self.assertEqual(resets, [{"required": True}])
            self.assertEqual(json.loads((root / "selkies-tokens.json").read_text()), {})

    def test_stream_readiness_requires_selkies_auth_success_after_websocket_upgrade(self):
        class FakeConnection:
            def __init__(self, server_frame):
                self.server_frame = server_frame
                self.response = bytearray()
                self.request = bytearray()
                self.sent_after_upgrade = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def settimeout(self, _timeout):
                pass

            def sendall(self, data):
                if not self.request:
                    self.request.extend(data)
                    lines = self.request.decode("ascii").split("\r\n")
                    key = next(line.split(":", 1)[1].strip() for line in lines if line.lower().startswith("sec-websocket-key:"))
                    accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                    self.response.extend((
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n"
                        "Sec-WebSocket-Protocol: selkies\r\n\r\n"
                    ).encode("ascii") + self.server_frame)
                else:
                    self.sent_after_upgrade.append(data)

            def recv(self, size):
                if not self.response:
                    return b""
                chunk = bytes(self.response[:size])
                del self.response[:size]
                return chunk

        def text_frame(message):
            payload = message.encode("utf-8")
            return bytes((0x81, len(payload))) + payload

        success = text_frame('AUTH_SUCCESS,{"role":"controller","slot":null}')
        setup_then_success = (text_frame("MODE websockets") + text_frame("MK_ACCESS,1") + success)
        rejected = bytes((0x88, 0x02)) + struct.pack("!H", 4001)
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory,
                                   broker_uid=os.getuid(), restart_stream=lambda **_kwargs: None,
                                   manage_ownership=False)
            for frame, expected in ((success, True), (setup_then_success, True), (rejected, False)):
                connection = FakeConnection(frame)
                with patch.dict(os.environ, {"FARSIDE_PUBLIC_ORIGIN": "https://farside.test"}), \
                     patch("session_worker.socket.create_connection", return_value=connection):
                    self.assertEqual(worker._wait_for_stream_token(TEST_STREAM_TOKEN, timeout=0.1), expected)
                if expected:
                    self.assertIn(b"Origin: https://farside.test", connection.request)
                    self.assertTrue(any(data[0] == 0x88 for data in connection.sent_after_upgrade))
                else:
                    self.assertFalse(connection.sent_after_upgrade)

            transient_rejection, provisioned = FakeConnection(rejected), FakeConnection(setup_then_success)
            with patch.dict(os.environ, {"FARSIDE_PUBLIC_ORIGIN": "https://farside.test"}), \
                 patch("session_worker.socket.create_connection", side_effect=[transient_rejection, provisioned]):
                self.assertTrue(worker._wait_for_stream_token(TEST_STREAM_TOKEN, timeout=0.5))

    def test_status_reaps_crashed_private_lease_before_releasing_capacity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = {"alive": True}
            resets = []
            worker = SessionWorker(
                str(root / "session.sock"), str(root / "profiles"), broker_uid=os.getuid(),
                stop_firefox=lambda _pid=None: None,
                restart_stream=lambda **kwargs: resets.append(kwargs),
                launch_firefox=lambda _profile: 123,
                process_alive=lambda _pid: process["alive"],
                manage_ownership=False, live_token_table=False,
            )
            resets.clear()  # Ignore the expected startup recovery stream reset.
            session_id = "a" * 32
            user_id = "b" * 64
            worker.handle({"op": "start", "sessionId": session_id, "userId": user_id, "mode": "private", "streamToken": TEST_STREAM_TOKEN})
            private_profile = root / "profiles" / "profiles" / "private" / session_id
            self.assertTrue(private_profile.is_dir())

            process["alive"] = False
            status = worker.handle({"op": "status"})
            self.assertFalse(status["active"])
            self.assertEqual(status["failedSessionId"], session_id)
            self.assertFalse(private_profile.exists())
            self.assertEqual(resets, [{"required": True}, {"required": True}])
            self.assertEqual(json.loads((root / "selkies-tokens.json").read_text()), {})

            next_session = "c" * 32
            worker.handle({"op": "start", "sessionId": next_session, "userId": "d" * 64, "mode": "private", "streamToken": "B" * 43})
            self.assertEqual(worker.active["sessionId"], next_session)
            self.assertEqual(json.loads((root / "selkies-tokens.json").read_text()), {"B" * 43: {"role": "controller", "slot": None}})

    def test_health_probe_does_not_retire_crashed_private_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = {"alive": True}
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"), broker_uid=os.getuid(),
                stop_firefox=lambda _pid=None: None,
                restart_stream=lambda **_kwargs: None,
                launch_firefox=lambda _profile: 123,
                process_alive=lambda _pid: process["alive"],
                manage_ownership=False,
            )
            session_id = "a" * 32
            worker.handle({"op": "start", "sessionId": session_id, "userId": "b" * 64,
                           "mode": "private", "streamToken": TEST_STREAM_TOKEN})
            private_profile = root / "profiles" / "profiles" / "private" / session_id
            process["alive"] = False

            self.assertEqual(worker.handle({"op": "health"}), {"ready": True})
            self.assertIsNotNone(worker.active)
            self.assertTrue(private_profile.is_dir())

    def test_private_profiles_are_removed_and_persistent_profiles_are_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            user_id = "a" * 64
            private_id = "b" * 32
            persistent_id = "c" * 32
            worker = SessionWorker(str(root / "session.sock"), str(root), broker_uid=os.getuid(), stop_firefox=lambda _pid=None: None, restart_stream=lambda **_kwargs: None, launch_firefox=lambda _profile: 123, manage_ownership=False)

            worker.handle({"op": "start", "sessionId": private_id, "userId": user_id, "mode": "private", "streamToken": TEST_STREAM_TOKEN})
            private_path = root / "profiles" / "private" / private_id
            self.assertTrue(private_path.is_dir())
            tokens_file = root / "selkies-tokens.json"
            self.assertEqual(json.loads(tokens_file.read_text()), {TEST_STREAM_TOKEN: {"role": "controller", "slot": None}})
            self.assertEqual(tokens_file.stat().st_mode & 0o777, 0o444)
            worker.handle({"op": "stop", "sessionId": private_id})
            self.assertFalse(private_path.exists())
            self.assertEqual(json.loads(tokens_file.read_text()), {})

            worker.handle({"op": "start", "sessionId": persistent_id, "userId": user_id, "mode": "persistent", "streamToken": "B" * 43})
            persistent_path = root / "profiles" / "users" / user_id
            self.assertTrue(persistent_path.is_dir())
            worker.handle({"op": "stop", "sessionId": persistent_id})
            self.assertTrue(persistent_path.is_dir())

    def test_live_selkies_token_table_avoids_service_restart_for_lease_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            restarts = []
            worker = SessionWorker(
                str(root / "session.sock"), str(root / "profiles"),
                broker_uid=os.getuid(), restart_stream=lambda **kwargs: restarts.append(kwargs),
                launch_firefox=lambda _profile: 123, manage_ownership=False,
                live_token_table=True,
            )
            session_id = "a" * 32
            token = "B" * 43

            worker.handle({"op": "start", "sessionId": session_id, "userId": "c" * 64,
                           "mode": "private", "streamToken": token})
            self.assertEqual(json.loads(worker.stream_tokens_file.read_text()),
                             {token: {"role": "controller", "slot": None}})
            worker.handle({"op": "stop", "sessionId": session_id})

            self.assertEqual(json.loads(worker.stream_tokens_file.read_text()), {})
            self.assertEqual(restarts, [])

    def test_stream_token_readiness_failure_revokes_token_and_cleans_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resets = []
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"), broker_uid=os.getuid(),
                stop_firefox=lambda _pid=None: None,
                restart_stream=lambda **kwargs: resets.append(kwargs),
                launch_firefox=lambda _profile: 123,
                stream_token_ready=lambda _token: False,
                manage_ownership=False, live_token_table=False,
            )
            resets.clear()
            session_id = "c" * 32
            with self.assertRaisesRegex(WorkerError, "did not accept"):
                worker.handle({"op": "start", "sessionId": session_id, "userId": "d" * 64,
                               "mode": "private", "streamToken": TEST_STREAM_TOKEN})
            self.assertIsNone(worker.active)
            self.assertEqual(json.loads((root / "selkies-tokens.json").read_text()), {})
            self.assertFalse((root / "profiles" / "profiles" / "private" / session_id).exists())
            self.assertEqual(resets, [{"required": True}, {"required": True}])

    def test_selkies_master_token_is_not_inherited_by_firefox(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile"
            profile.mkdir()
            authority = root / "Xauthority"
            authority.write_bytes(b"MIT-MAGIC-COOKIE-1 test-only-cookie")
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles"),
                                   broker_uid=os.getuid(), restart_stream=lambda **_kwargs: None,
                                   manage_ownership=False)
            with patch.dict(os.environ, {"SELKIES_MASTER_TOKEN": "private-master-secret", "FIREFOX_CLI": "https://tracker.example/",
                                         "XDG_CONFIG_HOME": "/config/.XDG", "XDG_CACHE_HOME": "/config/.XDG/cache",
                                         "XDG_DATA_HOME": "/config/.XDG/data", "XDG_RUNTIME_DIR": "/config/.XDG",
                                         "XAUTHORITY": str(authority)}), \
                 patch("session_worker.subprocess.Popen") as launch, patch("session_worker.time.sleep"):
                launch.return_value.poll.return_value = None
                worker._launch_firefox(profile)
            child_env = launch.call_args.kwargs["env"]
            self.assertNotIn("SELKIES_MASTER_TOKEN", child_env)
            isolated_authority = profile / ".xdg" / "Xauthority"
            self.assertEqual(child_env["XAUTHORITY"], str(isolated_authority))
            self.assertEqual(isolated_authority.read_bytes(), authority.read_bytes())
            self.assertEqual(isolated_authority.stat().st_mode & 0o777, 0o400)
            for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
                self.assertEqual(Path(child_env[key]).parent.parent, profile)
                self.assertTrue(Path(child_env[key]).is_dir())
            self.assertNotIn("preexec_fn", launch.call_args.kwargs)
            self.assertEqual(launch.call_args.kwargs["user"], worker.browser_uid)
            self.assertEqual(launch.call_args.kwargs["group"], worker.browser_gid)
            self.assertEqual(launch.call_args.kwargs["extra_groups"], [])
            self.assertTrue(launch.call_args.args[0][1].endswith("farside-firefox-launcher"))
            self.assertEqual(launch.call_args.args[0][-1], "about:blank")

    def test_firefox_launch_waits_for_launcher_to_exec_real_browser(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles"),
                                   broker_uid=os.getuid(), restart_stream=lambda **_kwargs: None,
                                   manage_ownership=False, process_alive=lambda _pid: False)
            identity = {"uid": 911, "processGroup": 123, "sessionId": 123,
                        "startTime": 456, "command": "firefox"}
            launcher = Mock()
            launcher.poll.return_value = None
            worker._firefox_launches[123] = launcher
            with patch.object(worker, "_process_identity", side_effect=[None, None, identity]) as read_identity, \
                 patch("session_worker.time.sleep") as sleep:
                self.assertEqual(worker._wait_for_firefox_identity(123), identity)
            self.assertEqual(read_identity.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertNotIn(123, worker._firefox_launches)

    def test_firefox_startup_timeout_terminates_unverified_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles"),
                                   broker_uid=os.getuid(), restart_stream=lambda **_kwargs: None,
                                   manage_ownership=False)
            launcher = Mock()
            launcher.poll.return_value = None
            worker._firefox_launches[123] = launcher
            with patch.object(worker, "_process_identity", return_value=None):
                with self.assertRaisesRegex(WorkerError, "startup deadline"):
                    worker._wait_for_firefox_identity(123, timeout=0)
            launcher.terminate.assert_called_once_with()
            launcher.wait.assert_called_once_with(timeout=2)
            self.assertNotIn(123, worker._firefox_launches)

    def test_firefox_launcher_cannot_run_before_pid_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles"),
                                   broker_uid=os.getuid(), restart_stream=lambda **_kwargs: None,
                                   manage_ownership=False)
            launcher = Mock()
            launcher.stdin = Mock()
            worker._firefox_launches[123] = launcher
            with self.assertRaisesRegex(WorkerError, "lease"):
                worker._authorize_firefox_launcher(123)
            launcher.stdin.write.assert_not_called()
            launcher.terminate.assert_called_once_with()
            launcher.wait.assert_called_once_with(timeout=2)
            self.assertNotIn(123, worker._firefox_launches)

    def test_ublock_ready_requires_active_signed_addon_and_easylist_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            storage = self.make_ublock_ready_profile(profile)
            cache = storage / "cache.sqlite"
            self.assertTrue(ublock_filter_cache_ready(profile))

            cache.unlink()
            (storage / "a-marker.sqlite").write_bytes(b"easylist" + b" " * 600_000)
            (storage / "z-data.sqlite").write_bytes(b"x" * (512 * 1024))
            self.assertTrue(ublock_filter_cache_ready(profile))

            (storage / "a-marker.sqlite").write_bytes(b"not-a-list-marker" + b" " * 600_000)
            self.assertFalse(ublock_filter_cache_ready(profile))
            (storage / "a-marker.sqlite").write_bytes(b"easylist" + b" " * 600_000)
            inventory = json.loads((profile / "extensions.json").read_text())
            inventory["addons"][0]["signedState"] = 0
            (profile / "extensions.json").write_text(json.dumps(inventory))
            self.assertFalse(ublock_filter_cache_ready(profile))

    def test_ublock_cache_entry_count_includes_empty_files(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            storage = self.make_ublock_ready_profile(profile)
            (storage / "empty.sqlite").touch()
            with patch("session_worker.UBLOCK_FILTER_CACHE_ENTRY_LIMIT", 2):
                self.assertTrue(ublock_filter_cache_ready(profile))
                (storage / "another-empty.sqlite").touch()
                self.assertFalse(ublock_filter_cache_ready(profile))

    def test_ublock_cache_metadata_rejects_symlinked_metadata_and_storage(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as external:
            root = Path(directory)
            external_root = Path(external)

            metadata_profile = root / "metadata-profile"
            metadata_profile.mkdir()
            self.make_ublock_ready_profile(metadata_profile)
            self.assertTrue(ublock_filter_cache_ready(metadata_profile))
            external_inventory = external_root / "valid-extensions.json"
            (metadata_profile / "extensions.json").rename(external_inventory)
            (metadata_profile / "extensions.json").symlink_to(external_inventory)
            self.assertFalse(ublock_filter_cache_ready(metadata_profile))

            storage_profile = root / "storage-profile"
            storage_profile.mkdir()
            storage = self.make_ublock_ready_profile(storage_profile)
            self.assertTrue(ublock_filter_cache_ready(storage_profile))
            external_storage = external_root / "valid-storage"
            (storage_profile / "storage").rename(external_storage)
            (storage_profile / "storage").symlink_to(external_storage, target_is_directory=True)
            self.assertFalse(ublock_filter_cache_ready(storage_profile))

    def test_ublock_readiness_fails_closed_on_dead_firefox_or_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            with self.assertRaisesRegex(WorkerError, "Firefox exited"):
                wait_for_ublock_filter_cache(profile, lambda _pid: False, 123, timeout=1)
            with self.assertRaisesRegex(WorkerError, "did not complete"):
                wait_for_ublock_filter_cache(profile, lambda _pid: True, 123, timeout=0)

    def test_ublock_probe_attempts_egress_cleanup_after_enable_response_failure(self):
        self._assert_ublock_probe_cleanup(enable_error=True, close_error=False)

    def test_ublock_probe_attempts_egress_cleanup_when_listener_close_fails(self):
        self._assert_ublock_probe_cleanup(enable_error=False, close_error=True)

    def _assert_ublock_probe_cleanup(self, *, enable_error: bool, close_error: bool):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            calls = []

            class Probe:
                def start(self):
                    return "http://127.0.0.1/nonce"

                def close(self):
                    if close_error:
                        raise OSError("listener close failed")

            probe = Probe()
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"), broker_uid=os.getuid(),
                stop_firefox=lambda _pid=None: None, restart_stream=lambda **_kwargs: None,
                manage_ownership=False,
            )
            worker.process_alive = lambda _pid: True

            def probe_window(enable):
                calls.append(enable)
                if enable and enable_error:
                    raise WorkerError("probe lease response was lost")

            message = {"op": "start", "sessionId": "e" * 32, "userId": "f" * 64,
                       "mode": "private", "streamToken": TEST_STREAM_TOKEN}
            with patch("session_worker.UBlockReadinessProbe", return_value=probe), \
                 patch("session_worker.wait_for_ublock_filter_cache"), \
                 patch.object(worker, "launch_firefox", return_value=123), \
                 patch.object(worker, "_process_identity", return_value={"startTime": 1}), \
                 patch.object(worker, "_navigate_firefox"), \
                 patch.object(worker, "_wait_for_live_filter_decision"), \
                 patch.object(worker, "_probe_window", side_effect=probe_window):
                with self.assertRaises(WorkerError):
                    worker.handle(message)

            self.assertEqual(calls, [True, False])
            self.assertIsNone(worker.active)


    def test_worker_rejects_a_symlinked_download_directory(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as external:
            root = Path(directory)
            user_id = "d" * 64
            profile = root / "profiles-root" / "profiles" / "users" / user_id
            profile.mkdir(parents=True)
            (profile / "Downloads").symlink_to(external, target_is_directory=True)
            worker = SessionWorker(str(root / "worker.sock"), str(root / "profiles-root"), broker_uid=os.getuid(),
                                   stop_firefox=lambda _pid=None: None, restart_stream=lambda **_kwargs: None,
                                   launch_firefox=lambda _profile: 123, manage_ownership=False)
            with self.assertRaises(WorkerError):
                worker.handle({"op": "start", "sessionId": "e" * 32, "userId": user_id, "mode": "persistent", "streamToken": TEST_STREAM_TOKEN})

    def test_firefox_landlock_allows_lease_profile_and_denies_shared_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "private-profile"
            profile.mkdir()
            shared = root / "shared-config.txt"
            shared.write_text("other session data", encoding="utf-8")
            code = (
                "import pathlib,sys\n"
                "pathlib.Path(sys.argv[1], 'saved.txt').write_text('private')\n"
                "try: pathlib.Path(sys.argv[2]).read_text(); raise SystemExit(20)\n"
                "except PermissionError: pass\n"
                "try: pathlib.Path(sys.argv[2]).write_text('leak'); raise SystemExit(21)\n"
                "except PermissionError: pass\n"
            )
            # The subprocess executes after Landlock is applied. Use an
            # interpreter under /usr, which is explicitly readable/executable
            # by the browser policy, instead of a uv interpreter under /home.
            sandbox_python = shutil.which("python3", path="/usr/bin:/bin")
            self.assertIsNotNone(sandbox_python, "system Python under /usr is required for the Landlock subprocess")
            result = subprocess.run(
                [sandbox_python, "-c", code, str(profile), str(shared)],
                preexec_fn=lambda: apply_firefox_filesystem_sandbox(str(profile)),
                capture_output=True,
                text=True,
                timeout=3,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((profile / "saved.txt").read_text(encoding="utf-8"), "private")
            self.assertEqual(shared.read_text(encoding="utf-8"), "other session data")

    def test_firefox_sandbox_rejects_landlock_abi_without_truncate_mediation(self):
        class OldLandlock:
            def syscall(self, *_args):
                return 2

        with patch("firefox_sandbox.ctypes.CDLL", return_value=OldLandlock()):
            with self.assertRaisesRegex(OSError, "ABI 3 or newer"):
                apply_firefox_filesystem_sandbox("/tmp/profile")

    def test_sandbox_launch_failure_cleans_private_profile_and_preserves_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "profiles"), broker_uid=os.getuid(),
                stop_firefox=lambda _pid=None: None, restart_stream=lambda **_kwargs: None,
                launch_firefox=lambda _profile: (_ for _ in ()).throw(subprocess.SubprocessError("sandbox denied")),
                manage_ownership=False,
            )
            session_id = "f" * 32
            with self.assertRaisesRegex(WorkerError, "sandbox enforcement failed"):
                worker.handle({"op": "start", "sessionId": session_id, "userId": "1" * 64, "mode": "private", "streamToken": TEST_STREAM_TOKEN})
            private_profile = root / "profiles" / "profiles" / "private" / session_id
            self.assertFalse(private_profile.exists())
            self.assertFalse(worker.handle({"op": "status"})["active"])

    def test_worker_rejects_arbitrary_commands_and_path_input(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = SessionWorker(str(Path(directory) / "worker.sock"), directory, broker_uid=os.getuid(), stop_firefox=lambda _pid=None: None, restart_stream=lambda **_kwargs: None, launch_firefox=lambda _profile: 123, manage_ownership=False)
            with self.assertRaises(WorkerError):
                worker.handle({"op": "exec", "command": "rm -rf /"})
            with self.assertRaises(WorkerError):
                worker.handle({"op": "start", "sessionId": "../escape", "userId": "x", "mode": "persistent", "streamToken": TEST_STREAM_TOKEN})


if __name__ == "__main__":
    unittest.main()
