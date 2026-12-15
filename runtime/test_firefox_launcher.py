from __future__ import annotations

import io
import unittest

from firefox_launcher import wait_for_worker_authorization


class FirefoxLauncherTests(unittest.TestCase):
    def test_launcher_waits_for_the_exact_worker_start_acknowledgment(self):
        stream = io.BytesIO(b"launch\n")
        wait_for_worker_authorization(stream)
        self.assertEqual(stream.read(), b"")

    def test_launcher_exits_when_worker_dies_before_persisting_its_pid(self):
        with self.assertRaisesRegex(SystemExit, "not authorized"):
            wait_for_worker_authorization(io.BytesIO(b""))

    def test_launcher_rejects_a_partial_or_unexpected_acknowledgment(self):
        with self.assertRaisesRegex(SystemExit, "not authorized"):
            wait_for_worker_authorization(io.BytesIO(b"laun"))


if __name__ == "__main__":
    unittest.main()
