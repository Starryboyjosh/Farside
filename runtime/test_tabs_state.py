from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tabs_state import TabStateBridge, validate_tab_snapshot


def tab(**overrides):
    result = {
        "id": 1,
        "windowId": 1,
        "index": 0,
        "active": True,
        "title": "Example",
        "url": "https://example.org/path",
    }
    result.update(overrides)
    return result


def snapshot(*tabs):
    return {"type": "snapshot", "tabs": list(tabs), "history": [], "bookmarks": [],
        "historySupported": False, "bookmarksSupported": False, "historyFresh": False,
        "bookmarksFresh": False, "libraryFresh": False}


class TabSnapshotValidationTests(unittest.TestCase):
    def test_accepts_minimal_web_and_about_blank_tabs(self):
        result = validate_tab_snapshot(snapshot(tab(), tab(
            id=2, index=1, active=False, title="New tab", url="about:blank",
        )))
        self.assertEqual([item["id"] for item in result["tabs"]], [1, 2])

    def test_rejects_unexpected_envelope_or_tab_fields(self):
        with self.assertRaises(ValueError):
            validate_tab_snapshot({"type": "snapshot", "tabs": [], "sessionId": "secret"})
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(debug="unexpected")))

    def test_rejects_duplicate_ids_and_multiple_active_tabs_in_a_window(self):
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(), tab(index=1)))
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(), tab(id=2, index=1, active=True)))

    def test_redacts_unsafe_urls_per_tab_without_discarding_the_snapshot(self):
        for url in (
            "http://user:secret@example.org/", "file:///etc/passwd", "javascript:alert(1)",
            "http://127.0.0.1/", "http://100.64.0.1/", "http://192.0.2.1/",
            "http://198.18.0.1/", "http://[2002::1]/", "data:text/html,hello", "about:config",
        ):
            with self.subTest(url=url):
                result = validate_tab_snapshot(snapshot(tab(), tab(id=2, index=1, active=False, url=url)))
                self.assertEqual(result["tabs"][0]["url"], "https://example.org/path")
                self.assertEqual(result["tabs"][1]["url"], "about:blank")

    def test_rejects_oversized_or_malformed_snapshots(self):
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(title="x" * 257)))
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(url="https://example.org/" + "x" * 1024)))
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(*(tab(id=index + 1, index=index, active=index == 0) for index in range(129))))
        with self.assertRaises(ValueError):
            validate_tab_snapshot(snapshot(tab(id=True)))

    def test_bounds_and_validates_firefox_owned_library_records(self):
        message = snapshot(tab())
        message["history"] = [{"title": "Recent", "url": "https://example.org/", "lastVisitTime": 123}]
        message["bookmarks"] = [{"title": "Saved", "url": "https://example.net/"}]
        message["historySupported"] = True
        message["bookmarksSupported"] = True
        message["historyFresh"] = True
        message["bookmarksFresh"] = True
        message["libraryFresh"] = True
        state = validate_tab_snapshot(message)
        self.assertEqual(state["history"][0]["lastVisitTime"], 123)
        self.assertEqual(state["bookmarks"][0]["url"], "https://example.net/")
        for key, value in (("history", [{"title": "x", "url": "https://example.org/", "lastVisitTime": True}]),):
            invalid = dict(message)
            invalid[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_tab_snapshot(invalid)
        for key, value in (("history", [{"title": "local", "url": "http://127.0.0.1/", "lastVisitTime": 1}]),
                           ("bookmarks", [{"title": "oversize", "url": "file:///private/file"}])):
            sanitized = dict(message)
            sanitized[key] = value
            self.assertEqual(validate_tab_snapshot(sanitized)[key], [])
        invalid = dict(message)
        invalid["history"] = [{"title": "x", "url": "https://example.org/", "lastVisitTime": index} for index in range(31)]
        with self.assertRaises(ValueError):
            validate_tab_snapshot(invalid)


class TabStateBridgeTests(unittest.TestCase):
    def test_accepts_only_expected_uid_and_removes_its_socket_on_close(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / "profile"
            profile.mkdir()
            received = threading.Event()

            bridge = TabStateBridge(
                profile, "a" * 32, browser_uid=os.getuid(), browser_gid=os.getgid(),
            )

            def wait_for_snapshot():
                for _ in range(100):
                    if bridge.state()["fresh"]:
                        received.set()
                        return
                    time.sleep(0.01)
                received.set()
            waiter = threading.Thread(target=wait_for_snapshot, daemon=True)
            bridge.start()
            waiter.start()
            sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                deeply_nested = "[" * 1200 + "0" + "]" * 1200
                sender.sendto(deeply_nested.encode(), str(bridge.socket_path))
                sender.sendto(json.dumps(snapshot(tab())).encode(), str(bridge.socket_path))
                self.assertTrue(received.wait(1))
                state = bridge.state()
                self.assertTrue(state["fresh"])
                self.assertEqual(state["tabs"][0]["url"], "https://example.org/path")
                self.assertGreater(state["observedAt"], 0)
            finally:
                sender.close()
                bridge.close()
                waiter.join(timeout=1)
            self.assertFalse(bridge.socket_path.exists())
            self.assertEqual(bridge.state(), {"tabs": [], "fresh": False, "observedAt": None, "history": [], "bookmarks": [],
                "historySupported": False, "bookmarksSupported": False, "historyFresh": False,
                "bookmarksFresh": False, "libraryFresh": False})

    def test_close_never_sends_to_its_own_datagram_queue(self):
        class Endpoint:
            def sendto(self, *_args):
                raise AssertionError("shutdown must not block sending to its own receive queue")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as temporary:
            bridge = TabStateBridge(Path(temporary) / "profile", "c" * 32,
                                    browser_uid=os.getuid(), browser_gid=os.getgid())
            bridge._socket = Endpoint()
            bridge.close()

    def test_rejects_snapshots_from_a_different_peer_uid(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / "profile"
            profile.mkdir()
            bridge = TabStateBridge(
                profile, "b" * 32, browser_uid=os.getuid() + 1, browser_gid=os.getgid(),
            )
            bridge.start()
            sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                sender.sendto(json.dumps(snapshot(tab())).encode(), str(bridge.socket_path))
                time.sleep(0.05)
                self.assertFalse(bridge.state()["fresh"])
                self.assertEqual(bridge.state()["tabs"], [])
            finally:
                sender.close()
                bridge.close()


if __name__ == "__main__":
    unittest.main()
