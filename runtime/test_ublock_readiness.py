"""Unit tests for the nonce-scoped uBlock behavioral probe."""

from __future__ import annotations

import unittest
from pathlib import Path
from urllib.parse import urlsplit
from http.client import HTTPConnection
from unittest.mock import patch

import ublock_readiness
from broker import WorkerClient
from probe_contract import (
    FIREFOX_NAVIGATION_MAX_SECONDS,
    MAX_TRACKER_ATTEMPTS,
    PROBE_RETRY_HORIZON_SECONDS,
    PROBE_RETRY_INTERVAL_SECONDS,
    PROBE_WINDOW_SAFETY_SECONDS,
    PROBE_WINDOW_TIMEOUT_SECONDS,
    READINESS_TIMEOUT_SECONDS,
    WORKER_RPC_TIMEOUT_SECONDS,
)


class UBlockReadinessProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = ublock_readiness.UBlockReadinessProbe(port=0)
        with patch.object(ublock_readiness, "require_loopback_resolution"):
            self.base = self.probe.start()

    def tearDown(self) -> None:
        self.probe.close()

    def get(self, path: str) -> bytes:
        target = urlsplit(self.base)
        connection = HTTPConnection("127.0.0.1", target.port, timeout=2)
        request_path = path if path.startswith((f"/{self.probe.nonce}/", "/pagead/")) else f"/{self.probe.nonce}{path}"
        connection.request("GET", request_path, headers={"Host": target.hostname})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        if response.status >= 400:
            raise RuntimeError(f"probe test request failed with HTTP {response.status}")
        return body

    def test_only_nonce_routes_are_served_and_transport_witness_is_observed(self) -> None:
        page = self.get("").decode()
        self.assertIn(self.probe.nonce, page)
        self.get("/witness.gif")
        self.assertTrue(self.probe.control_loaded.is_set())
        with self.assertRaises(RuntimeError):
            self.get("/wrong/witness.gif")

    def test_ready_requires_blocked_report_without_tracker_request(self) -> None:
        self.get("/witness.gif")
        self.get("/result?state=blocked&attempt=0")
        self.assertTrue(self.probe.ready.is_set())
        self.assertEqual(self.probe.blocked_attempts, {0})
        self.assertEqual(self.probe.first_blocked_attempt, 0)

    def test_tracker_request_cannot_be_reported_as_successful_block(self) -> None:
        self.get("/witness.gif")
        self.get(f"/pagead/landing?nonce={self.probe.nonce}&attempt=0")
        self.get("/result?state=loaded&attempt=0")
        self.get("/result?state=blocked&attempt=0")
        self.assertFalse(self.probe.ready.is_set())
        self.assertEqual(self.probe.reported_loaded_attempts, {0})
        self.assertEqual(self.probe.blocked_attempts, set())

    def test_hostname_must_resolve_to_the_exact_probe_listener(self) -> None:
        with patch.object(ublock_readiness.socket, "getaddrinfo", return_value=[
            (2, 1, 6, "", ("127.0.0.2", 80)),
        ]):
            with self.assertRaises(RuntimeError):
                ublock_readiness.require_loopback_resolution(ublock_readiness.TRACKER_HOST)

    def test_invalid_attempt_does_not_open_readiness_gate(self) -> None:
        self.get("/witness.gif")
        self.get("/result?state=blocked&attempt=999")
        self.assertFalse(self.probe.ready.is_set())

    def test_retry_budget_covers_the_full_readiness_deadline(self) -> None:
        covered_seconds = MAX_TRACKER_ATTEMPTS * PROBE_RETRY_INTERVAL_SECONDS
        self.assertGreaterEqual(covered_seconds, PROBE_RETRY_HORIZON_SECONDS)
        self.assertGreater(READINESS_TIMEOUT_SECONDS, PROBE_RETRY_HORIZON_SECONDS)
        self.assertLessEqual(
            covered_seconds,
            PROBE_RETRY_HORIZON_SECONDS + PROBE_RETRY_INTERVAL_SECONDS,
        )
        self.assertLessEqual(READINESS_TIMEOUT_SECONDS, PROBE_RETRY_HORIZON_SECONDS + 10)

    def test_http_startup_timeout_exceeds_worker_rpc_and_probe_budgets(self) -> None:
        nginx = Path(ublock_readiness.__file__).with_name("farside-nginx.conf")
        config = nginx.read_text(encoding="utf-8")
        worker_rpc_timeout = WorkerClient("unused").timeout
        pre_readiness_bound = 20 + 12 + 8 + FIREFOX_NAVIGATION_MAX_SECONDS
        failure_cleanup_bound = FIREFOX_NAVIGATION_MAX_SECONDS + 4 + 20 + 7
        startup_and_cleanup_margin = 30
        nginx_timeout = 320
        self.assertEqual(worker_rpc_timeout, WORKER_RPC_TIMEOUT_SECONDS)
        self.assertIn(f"proxy_read_timeout {nginx_timeout}s;", config)
        self.assertGreaterEqual(
            PROBE_WINDOW_TIMEOUT_SECONDS,
            FIREFOX_NAVIGATION_MAX_SECONDS + READINESS_TIMEOUT_SECONDS + PROBE_WINDOW_SAFETY_SECONDS,
        )
        self.assertGreaterEqual(
            worker_rpc_timeout,
            pre_readiness_bound + READINESS_TIMEOUT_SECONDS + failure_cleanup_bound + startup_and_cleanup_margin,
        )
        self.assertGreater(nginx_timeout, worker_rpc_timeout)
        nft_rules = Path(ublock_readiness.__file__).with_name("egress.nft").read_text(encoding="utf-8")
        self.assertIn(f"timeout {PROBE_WINDOW_TIMEOUT_SECONDS}s", nft_rules)

    def test_page_stops_retrying_after_a_block_decision(self) -> None:
        page = self.probe._page()
        self.assertIn(f"if(blocked||attempt>={MAX_TRACKER_ATTEMPTS}) return;", page)
        self.assertIn("if(state==='blocked') blocked=true", page)
        self.assertNotIn("setTimeout(probe,250);};\n  node.src", page)


if __name__ == "__main__":
    unittest.main()
