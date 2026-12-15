#!/usr/bin/env python3
"""Exercise critical loopback reply and expiry rules in a disposable namespace."""

from __future__ import annotations

import os
import socket
import subprocess
import time
import unittest


def start_listener(port: int, uid: int) -> int:
    pid = os.fork()
    if pid == 0:
        if uid:
            os.setgid(uid)
            os.setuid(uid)
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(8)
        while True:
            client, _ = listener.accept()
            with client:
                try:
                    client.recv(16)
                    client.sendall(b"ok")
                except OSError:
                    pass
    return pid


def connect_as(port: int, uid: int, *, expected_success: bool) -> None:
    pid = os.fork()
    if pid == 0:
        if uid:
            os.setgid(uid)
            os.setuid(uid)
        client = socket.socket()
        client.settimeout(1.2)
        result = client.connect_ex(("127.0.0.1", port))
        if result == 0:
            try:
                client.sendall(b"test")
                result = 0 if client.recv(2) == b"ok" else 1
            except OSError:
                result = 1
        client.close()
        success = result == 0
        os._exit(0 if success == expected_success else 1)
    _, status = os.waitpid(pid, 0)
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise AssertionError(f"uid {uid} connection to {port} had unexpected result")


class EgressRuleIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("FARSIDE_RUN_EGRESS_LIVE_TESTS") == "1",
        "requires explicit opt-in inside a disposable egress network namespace",
    )
    def test_stream_replies_pass_control_is_blocked_and_probe_expires(self) -> None:
        if os.geteuid() != 0:
            self.skipTest("requires root inside the disposable egress container")
        pids = [
            start_listener(3000, 33),
            start_listener(8082, 911),
            start_listener(80, 0),
            start_listener(3031, 0),
        ]
        try:
            time.sleep(0.2)
            # The pre-drop reply exception must preserve the Selkies response
            # for both the root token probe and the Nginx stream proxy, plus
            # the root-owned controller and readiness listener responses.
            connect_as(3000, 0, expected_success=True)
            connect_as(8082, 33, expected_success=True)
            connect_as(3031, 0, expected_success=True)

            subprocess.run(
                ["nft", "add", "element", "inet", "farside_egress", "browser_loopback_window",
                 "{", "127.0.0.1", ".", "80", "timeout", "2s", "}"],
                check=True, timeout=3,
            )
            connect_as(80, 911, expected_success=True)
            connect_as(3031, 911, expected_success=False)
            time.sleep(2.2)
            connect_as(80, 911, expected_success=False)
        finally:
            for pid in pids:
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass
            for pid in pids:
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass


if __name__ == "__main__":
    unittest.main()
