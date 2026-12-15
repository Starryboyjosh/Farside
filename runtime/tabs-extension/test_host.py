#!/usr/bin/env python3
"""Stdlib tests for the Firefox tab native-messaging host."""

from __future__ import annotations

import io
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path


THIS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR))
import host  # noqa: E402  (the source directory intentionally has a hyphen)


def valid_tab(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": 1,
        "windowId": 10,
        "index": 0,
        "active": True,
        "title": "Example",
        "url": "https://example.test/path",
    }
    value.update(overrides)
    return value


def valid_snapshot(*tabs: dict[str, object]) -> dict[str, object]:
    return {"type": "snapshot", "tabs": list(tabs or (valid_tab(),)), "history": [], "bookmarks": [],
        "historySupported": False, "bookmarksSupported": False, "historyFresh": False,
        "bookmarksFresh": False, "libraryFresh": False}


def frame(value: bytes) -> bytes:
    return struct.pack("<I", len(value)) + value


class HostValidationTests(unittest.TestCase):
    def test_minimizes_unknown_fields(self) -> None:
        message = valid_snapshot(
            valid_tab(secret="must not be forwarded"),
        )
        message["debug"] = {"token": "must not be forwarded"}
        self.assertEqual(
            host.validate_snapshot(message),
            valid_snapshot(valid_tab()),
        )

    def test_valid_urls_and_about_blank(self) -> None:
        self.assertEqual(host.validate_url("about:blank"), "about:blank")
        self.assertEqual(host.validate_url("http://example.test:8080/x#fragment"), "http://example.test:8080/x#fragment")
        self.assertEqual(host.validate_url("HTTPS://example.test"), "HTTPS://example.test")

    def test_rejects_credentials_and_non_web_urls(self) -> None:
        for value in (
            "https://alice:secret@example.test/",
            "https://alice@example.test/",
            "file:///tmp/secret",
            "javascript:alert(1)",
            "about:config",
            "http://localhost/",
            "http://127.0.0.1/",
            "http://192.168.1.1/",
            "https:///missing-host",
            "https://example.test:invalid/",
        ):
            with self.subTest(value=value):
                with self.assertRaises(host.ValidationError):
                    host.validate_url(value)

    def test_redacts_unsupported_urls_per_tab_before_forwarding(self) -> None:
        result = host.validate_snapshot(valid_snapshot(
            valid_tab(),
            valid_tab(id=2, windowId=10, index=1, active=False, url="http://[2001:2::1]/"),
        ))
        self.assertEqual(result["tabs"][0]["url"], "https://example.test/path")
        self.assertEqual(result["tabs"][1]["url"], "about:blank")

    def test_rejects_tab_shape_attacks(self) -> None:
        cases = (
            {"id": True},
            {"id": 0},
            {"windowId": 0},
            {"index": -1},
            {"active": 1},
            {"title": "x" * (host.MAX_TITLE_BYTES + 1)},
            {"url": "https://example.test/" + "x" * host.MAX_URL_BYTES},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(host.ValidationError):
                    host.validate_snapshot(valid_snapshot(valid_tab(**overrides)))

    def test_drops_special_ipv6_library_entries_without_rejecting_live_tabs(self) -> None:
        message = valid_snapshot()
        message["historySupported"] = True
        message["historyFresh"] = True
        message["libraryFresh"] = True
        message["history"] = [{"title": "Special address", "url": "https://[2001::1]/", "lastVisitTime": 1},
                              {"title": "Public", "url": "https://example.test/", "lastVisitTime": 2}]
        result = host.validate_snapshot(message)
        self.assertEqual([entry["title"] for entry in result["history"]], ["Public"])
        self.assertEqual(result["tabs"], [valid_tab()])

    def test_rejects_duplicate_ids_and_multiple_active_tabs_in_one_window(self) -> None:
        with self.assertRaises(host.ValidationError):
            host.validate_snapshot(valid_snapshot(valid_tab(), valid_tab(index=1)))
        with self.assertRaises(host.ValidationError):
            host.validate_snapshot(
                valid_snapshot(
                    valid_tab(),
                    valid_tab(id=2, index=1),
                )
            )

    def test_rejects_too_many_tabs(self) -> None:
        tabs = [valid_tab(id=index + 1, windowId=index + 1) for index in range(host.MAX_TABS + 1)]
        with self.assertRaises(host.ValidationError):
            host.validate_snapshot(valid_snapshot(*tabs))

    def test_rejects_oversized_datagram(self) -> None:
        huge_base = 10**1499
        tabs = [
            valid_tab(
                id=huge_base + index,
                windowId=huge_base + index,
                active=False,
                title="t" * host.MAX_TITLE_BYTES,
                url="https://example.test/" + "u" * (host.MAX_URL_BYTES - len("https://example.test/")),
            )
            for index in range(host.MAX_TABS)
        ]
        with self.assertRaises(host.ValidationError):
            host.encode_snapshot(valid_snapshot(*tabs))


class HostProtocolTests(unittest.TestCase):
    def test_rejects_malformed_frames_before_json(self) -> None:
        with self.assertRaises(host.ProtocolError):
            host.read_frame(io.BytesIO(struct.pack("<I", host.MAX_MESSAGE_BYTES + 1)))
        with self.assertRaises(host.ProtocolError):
            host.read_frame(io.BytesIO(frame(b"not-json")))
        with self.assertRaises(host.ProtocolError):
            host.read_frame(io.BytesIO(frame(b"NaN")))
        with self.assertRaises(host.ProtocolError):
            host.read_frame(io.BytesIO(frame(b"[]")))
        with self.assertRaises(host.ProtocolError):
            host.read_frame(io.BytesIO(frame(b'{"type":"snapshot","type":"snapshot","tabs":[]}')))

    def test_process_stream_ignores_invalid_snapshot_and_forwards_valid_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = os.path.join(directory, "t")
            receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            receiver.bind(destination)
            try:
                invalid = {"type": "snapshot", "tabs": [{"id": 1, "url": "file:///secret"}]}
                valid = valid_snapshot()
                payload = frame(json.dumps(invalid).encode()) + frame(json.dumps(valid).encode())
                errors = io.StringIO()
                result = host.process_stream(
                    io.BytesIO(payload), socket_path=destination, error_stream=errors
                )
                self.assertEqual(result, 0)
                forwarded = json.loads(receiver.recv(200_000).decode())
                self.assertEqual(forwarded, valid)
                self.assertIn("rejected snapshot", errors.getvalue())
            finally:
                receiver.close()

    def test_sends_one_json_line_to_worker_socket(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = os.path.join(directory, "t")
            receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            receiver.bind(destination)
            try:
                sent = host.send_snapshot(valid_snapshot(), socket_path=destination)
                payload = receiver.recv(200_000)
                self.assertEqual(sent, len(payload))
                self.assertEqual(payload[-1:], b"\n")
                self.assertEqual(json.loads(payload), valid_snapshot())
            finally:
                receiver.close()

    def test_socket_path_uses_home_without_creating_it(self) -> None:
        self.assertEqual(
            host.socket_path_from_environment({"HOME": "/profile"}),
            "/profile/.fs/t",
        )
        with self.assertRaises(host.HostError):
            host.socket_path_from_environment({"HOME": "relative"})

    def test_verifies_exact_firefox_extension_argument(self) -> None:
        host.verify_extension_id(["host.py", "/native-host.json", host.EXPECTED_EXTENSION_ID])
        for argv in (
            ["host.py"],
            ["host.py", "/native-host.json", "other@example.org"],
            ["host.py", "/native-host.json", host.EXPECTED_EXTENSION_ID, "extra"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(host.HostError):
                    host.verify_extension_id(argv)


class ManifestTests(unittest.TestCase):
    def test_permissions_and_fixed_id_are_narrow(self) -> None:
        manifest = json.loads((THIS_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["permissions"]), {"tabs", "history", "bookmarks", "nativeMessaging"})
        self.assertNotIn("content_scripts", manifest)
        self.assertEqual(
            manifest["browser_specific_settings"]["gecko"]["id"],
            host.EXPECTED_EXTENSION_ID,
        )

        native = json.loads((THIS_DIR / "native-messaging-host.json").read_text(encoding="utf-8"))
        self.assertEqual(native["allowed_extensions"], [host.EXPECTED_EXTENSION_ID])
        self.assertEqual(native["name"], host.NATIVE_HOST_NAME)
        self.assertEqual(native["type"], "stdio")


if __name__ == "__main__":
    unittest.main()
