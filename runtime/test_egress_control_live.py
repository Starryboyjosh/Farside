#!/usr/bin/env python3
"""Exercise the real HTTP-to-nft controller inside an isolated net namespace."""

from __future__ import annotations

import http.client
import os
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, "/")
from egress_control import CONTROL_HOST, CONTROL_PORT, NftWindow, ControlServer


class LiveNftControlTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("FARSIDE_RUN_EGRESS_LIVE_TESTS") == "1",
        "requires explicit opt-in inside a disposable egress network namespace",
    )
    def test_fixed_http_operations_add_and_remove_only_the_probe_tuple(self) -> None:
        if os.geteuid() != 0:
            self.skipTest("requires root inside the disposable egress container")
        server = ControlServer((CONTROL_HOST, CONTROL_PORT), NftWindow())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for method in ("POST", "POST"):
                connection = http.client.HTTPConnection(CONTROL_HOST, CONTROL_PORT, timeout=2)
                connection.request(method, "/probe-window", body="{}", headers={"Content-Type": "application/json"})
                response = connection.getresponse()
                body = response.read()
                connection.close()
                self.assertEqual(response.status, 200, body)
            listing = subprocess.run(["nft", "list", "set", "inet", "farside_egress", "browser_loopback_window"],
                                     capture_output=True, text=True, check=True, timeout=3).stdout
            self.assertIn("127.0.0.1 . 80", listing)

            connection = http.client.HTTPConnection(CONTROL_HOST, CONTROL_PORT, timeout=2)
            connection.request("DELETE", "/probe-window")
            response = connection.getresponse()
            body = response.read()
            connection.close()
            self.assertEqual(response.status, 200, body)
            listing = subprocess.run(["nft", "list", "set", "inet", "farside_egress", "browser_loopback_window"],
                                     capture_output=True, text=True, check=True, timeout=3).stdout
            self.assertNotIn("127.0.0.1 . 80", listing)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
