"""Focused tests for the fixed egress probe-window control surface."""

from __future__ import annotations

import unittest
from pathlib import Path

from egress_control import (
    NftResult,
    NftWindow,
    RequestError,
    validate_request,
    nft_argv,
)
from probe_contract import PROBE_WINDOW_TIMEOUT_SECONDS


EGRESS_RULES = Path(__file__).with_name("egress.nft")


class EgressControlRequestTests(unittest.TestCase):
    def test_enable_and_disable_requests_have_fixed_shapes(self) -> None:
        self.assertEqual(validate_request("POST", "/probe-window", b"{}"), "enable")
        self.assertEqual(validate_request("DELETE", "/probe-window", b""), "disable")

    def test_enable_also_accepts_an_empty_body(self) -> None:
        self.assertEqual(validate_request("POST", "/probe-window", b""), "enable")

    def test_unknown_requests_are_rejected(self) -> None:
        cases = (
            ("POST", "/probe-window?extra=1", b"{}", 404),
            ("GET", "/probe-window", b"", 405),
            ("POST", "/other", b"{}", 404),
            ("POST", "/probe-window", b'{"enabled":true}', 400),
            ("DELETE", "/probe-window", b"{}", 400),
        )
        for method, target, body, status in cases:
            with self.subTest(method=method, target=target):
                with self.assertRaises(RequestError) as raised:
                    validate_request(method, target, body)
                self.assertEqual(raised.exception.status, status)

    def test_nft_rules_make_the_http_port_root_only(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        self.assertIn('meta skuid 0 ip daddr 127.0.0.1 tcp dport 3031 accept', rules)
        self.assertIn('meta skuid 911 ip daddr 127.0.0.1 tcp dport 3031 drop', rules)
        self.assertIn('ct direction reply ct original ip saddr 127.0.0.1 ct original ip daddr 127.0.0.1 ct original proto-dst 8082 accept', rules)
        self.assertIn('oifname "lo" meta skuid 911 drop', rules)

    def test_nft_rules_block_private_address_translation_and_tunnel_ranges(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        for prefix in (
            "192.88.99.0/24",  # Deprecated IPv4 6to4 relay anycast.
            "::/96",  # Deprecated IPv4-compatible IPv6 addresses.
            "64:ff9b::/96",  # Well-known NAT64 prefix.
            "64:ff9b:1::/48",  # Local-use NAT64 prefix.
            "2001::/32",  # Teredo.
            "2002::/16",  # 6to4 embeds a destination IPv4 address.
            "fec0::/10",  # Deprecated IPv6 site-local space.
        ):
            with self.subTest(prefix=prefix):
                self.assertIn(prefix, rules)

    def test_nft_output_blocks_ipv6_non_global_and_special_purpose_before_conntrack(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        output = rules.split("chain output {", 1)[1].split("\n  }", 1)[0]
        self.assertIn("2001::/23", output)
        self.assertIn("ip6 daddr != 2000::/3 drop", output)
        established = output.index("ct state established,related accept")
        for policy in (
            "meta nfproto ipv6 meta l4proto udp udp dport 53 drop",
            "meta nfproto ipv6 meta l4proto tcp tcp dport 53 drop",
            "ip daddr {",
            "ip6 daddr {",
            "ip6 daddr != 2000::/3 drop",
        ):
            with self.subTest(policy=policy):
                self.assertLess(output.index(policy), established)

    def test_nft_output_allows_dns_only_over_the_configured_ipv4_resolvers(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        output = rules.split("chain output {", 1)[1].split("\n  }", 1)[0]
        self.assertIn("meta nfproto ipv6 meta l4proto udp udp dport 53 drop", output)
        self.assertIn("meta nfproto ipv6 meta l4proto tcp tcp dport 53 drop", output)

    def test_nft_output_preserves_only_required_private_replies_before_destination_drops(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        output = rules.split("chain output {", 1)[1].split("\n  }", 1)[0]
        loopback_reply = (
            "oifname \"lo\" meta skuid 0 ct direction reply ip daddr 127.0.0.1 "
            "ct original ip saddr 127.0.0.1 ct original ip daddr 127.0.0.1 "
            "ct original proto-dst { 80, 3000, 3031 } accept"
        )
        gateway_reply = (
            "ct direction reply ip daddr 172.30.0.3 ct original ip saddr 172.30.0.3 "
            "ct original ip daddr 172.30.0.2 ct original proto-dst 3000 accept"
        )
        self.assertIn(loopback_reply, output)
        self.assertIn(gateway_reply, output)
        self.assertLess(output.index(loopback_reply), output.index('oifname "lo" drop'))
        self.assertLess(output.index(gateway_reply), output.index("ip daddr {"))

    def test_root_stream_probe_request_and_nginx_reply_are_loopback_scoped(self) -> None:
        rules = Path(EGRESS_RULES).read_text(encoding="utf-8")
        output = rules.split("chain output {", 1)[1].split("\n  }", 1)[0]
        request = 'oifname "lo" meta skuid 0 ip daddr 127.0.0.1 tcp dport 3000 accept'
        reply = (
            'oifname "lo" meta skuid 33 ct direction reply ct original ip saddr 127.0.0.1 '
            'ct original ip daddr 127.0.0.1 ct original proto-dst 3000 accept'
        )
        selkies_reply = (
            'oifname "lo" meta skuid 911 ct direction reply ct original ip saddr 127.0.0.1 '
            'ct original ip daddr 127.0.0.1 ct original proto-dst 3000 accept'
        )
        self.assertIn(request, output)
        self.assertIn(reply, output)
        self.assertIn(selkies_reply, output)
        self.assertLess(output.index(request), output.index('oifname "lo" drop'))
        self.assertLess(output.index(reply), output.index('oifname "lo" drop'))
        self.assertLess(output.index(selkies_reply), output.index('oifname "lo" meta skuid 911 drop'))

    def test_gateway_and_egress_addresses_are_both_runtime_configurable(self) -> None:
        compose = Path(__file__).with_name("compose.yaml").read_text(encoding="utf-8")
        dockerfile = Path(__file__).with_name("Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FARSIDE_EGRESS_IP: ${FARSIDE_EGRESS_IP:-172.30.0.2}", compose)
        self.assertIn("s/172.30.0.2/${FARSIDE_EGRESS_IP:-172.30.0.2}/g", dockerfile)

    def test_egress_firewall_controller_restarts_after_host_or_process_restart(self) -> None:
        compose = Path(__file__).with_name("compose.yaml").read_text(encoding="utf-8")
        egress = compose.split("  egress:\n", 1)[1].split("\n  browser:\n", 1)[0]
        browser = compose.split("  browser:\n", 1)[1].split("\n  broker:\n", 1)[0]
        self.assertIn("restart: unless-stopped", egress)
        self.assertIn("network_mode: service:egress", browser)


class EgressControlNftTests(unittest.TestCase):
    def test_enable_argv_is_fixed_to_the_single_tuple(self) -> None:
        self.assertEqual(
            nft_argv("enable"),
            [
                "nft", "add", "element", "inet", "farside_egress",
                "browser_loopback_window", "{", "127.0.0.1", ".", "80",
                "timeout", f"{PROBE_WINDOW_TIMEOUT_SECONDS}s", "}",
            ],
        )

    def test_disable_argv_is_fixed_to_the_single_tuple(self) -> None:
        self.assertEqual(
            nft_argv("disable"),
            [
                "nft", "delete", "element", "inet", "farside_egress",
                "browser_loopback_window", "{", "127.0.0.1", ".", "80", "}",
            ],
        )

    def test_repeated_enable_accepts_an_existing_window_without_invalid_refresh(self) -> None:
        calls: list[list[str]] = []
        results = [NftResult(1, stderr="Error: File exists"), NftResult(0), NftResult(0)]

        def runner(argv: list[str]) -> NftResult:
            calls.append(argv)
            return results.pop(0)

        NftWindow(runner=runner).enable()
        self.assertEqual(calls, [nft_argv("enable"), nft_argv("refresh"), nft_argv("enable")])

    def test_repeated_disable_treats_missing_element_as_success(self) -> None:
        calls: list[list[str]] = []

        def runner(argv: list[str]) -> NftResult:
            calls.append(argv)
            return NftResult(1, stderr="No such file or directory")

        NftWindow(runner=runner).disable()
        self.assertEqual(calls, [nft_argv("disable")])


if __name__ == "__main__":
    unittest.main()
