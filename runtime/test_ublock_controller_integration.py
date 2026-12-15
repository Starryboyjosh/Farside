#!/usr/bin/env python3
"""Exercise stale uBlock cache rejection through the real nft controller."""

from __future__ import annotations

import json
import os
import secrets
import argparse
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from ublock_test_display import authenticated_display

sys.path.insert(0, "/usr/local/bin")
from egress_control import CONTROL_HOST, CONTROL_PORT, ControlServer, NftWindow  # noqa: E402
import session_worker  # noqa: E402
from session_worker import SessionWorker, WorkerError, ublock_filter_cache_ready  # noqa: E402
from ublock_readiness import UBlockReadinessProbe  # noqa: E402


def seed_stale_cache(profile: Path, *, active: bool) -> None:
    extension_uuid = "12345678-1234-4234-9234-123456789abc"
    (profile / "extensions.json").write_text(json.dumps({"addons": [{
        "id": "uBlock0@raymondhill.net", "active": active,
        "userDisabled": not active, "signedState": 2,
    }]}), encoding="utf-8")
    uuid_map = json.dumps(json.dumps({"uBlock0@raymondhill.net": extension_uuid}))
    (profile / "prefs.js").write_text(
        f'user_pref("extensions.webextensions.uuids", {uuid_map});\n', encoding="utf-8")
    storage = profile / "storage/default" / f"moz-extension+++{extension_uuid}" / "idb"
    storage.mkdir(parents=True, exist_ok=True)
    (storage / "cache.sqlite").write_bytes(b"stale filter data easylist" + b" " * (512 * 1024))


def request_window(method: str) -> None:
    request = urllib.request.Request(
        f"http://{CONTROL_HOST}:{CONTROL_PORT}/probe-window",
        data=b"{}" if method == "POST" else None,
        headers={"Content-Type": "application/json"}, method=method,
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        if response.status != 200:
            raise RuntimeError(f"probe controller returned HTTP {response.status}")


def window_is_present() -> bool:
    listing = subprocess.run(
        ["nft", "list", "set", "inet", "farside_egress", "browser_loopback_window"],
        capture_output=True, text=True, check=True, timeout=3,
    ).stdout
    return "127.0.0.1 . 80" in listing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("inactive-cache", "stale-active-cache"), required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run as root in the disposable NET_ADMIN container")
    subprocess.run(["nft", "-f", "/etc/farside/egress.nft"], check=True, timeout=5)
    controller = ControlServer((CONTROL_HOST, CONTROL_PORT), NftWindow())
    controller_thread = threading.Thread(target=controller.serve_forever, daemon=True)
    controller_thread.start()
    try:
        with authenticated_display():
            run_case(args)
    finally:
        controller.shutdown()
        controller.server_close()
        controller_thread.join(timeout=2)
    return 0


def run_case(args: argparse.Namespace) -> None:
    # Prove this server is wired to the real nft table before sending a
    # worker request; then ensure the table starts closed for the test.
    request_window("POST")
    if not window_is_present():
        raise RuntimeError("HTTP controller did not open the nftables probe tuple")
    request_window("DELETE")
    if window_is_present():
        raise RuntimeError("HTTP controller did not close the nftables probe tuple")

    # The persistent lease adds a 64-byte user ID before its native socket.
    with tempfile.TemporaryDirectory(prefix="n-", dir="/t") as directory:
        root = Path(directory)
        generation_marker = root / "browser-generation"
        generation_marker.write_text(secrets.token_hex(16), encoding="ascii")
        generation_marker.chmod(0o600)
        recycle_requested = threading.Event()
        worker = SessionWorker(
            str(root / "worker.sock"), str(root / "store"), broker_uid=0,
            restart_stream=lambda **_kwargs: None,
            stream_token_ready=lambda _token: True,
            manage_ownership=True,
            container_generation_file=str(generation_marker),
            recycle_container=recycle_requested.set,
        )
        original_wait = session_worker.wait_for_ublock_filter_cache
        probes: list[UBlockReadinessProbe] = []

        class TrackedProbe(UBlockReadinessProbe):
            def __init__(self):
                super().__init__()
                probes.append(self)

        original_decision = worker._wait_for_live_filter_decision

        def check_stale_cache(profile, process_alive, pid, **kwargs):
            seed_stale_cache(profile, active=args.case == "stale-active-cache")
            should_pass = args.case == "stale-active-cache"
            if ublock_filter_cache_ready(profile) is not should_pass:
                raise RuntimeError("stale-cache test fixture did not match the requested cache-gate case")
            if not should_pass:
                return original_wait(profile, process_alive, pid, **kwargs)
            return original_wait(profile, process_alive, pid, timeout=2, minimum_startup_age=0)

        session_worker.wait_for_ublock_filter_cache = check_stale_cache
        session_worker.UBlockReadinessProbe = TrackedProbe
        if args.case == "stale-active-cache":
            def observe_absent_addon(probe, firefox_pid, deadline):
                return original_decision(probe, firefox_pid, min(deadline, time.monotonic() + 8))
            worker._wait_for_live_filter_decision = observe_absent_addon
        session_id = secrets.token_hex(16)
        rejection = ""
        try:
            worker.handle({
                "op": "start", "sessionId": session_id,
                "userId": "a" * 64, "mode": "persistent",
                "streamToken": secrets.token_urlsafe(32),
            })
        except WorkerError as exc:
            expected_error = ("uBlock filter initialization did not complete"
                              if args.case == "inactive-cache"
                              else "current Firefox process did not pass the uBlock readiness probe")
            if expected_error not in str(exc):
                raise RuntimeError(f"worker rejected startup for an unexpected reason: {exc}") from exc
            rejection = str(exc)
        else:
            raise RuntimeError("worker accepted startup with inactive uBlock and stale filter cache")

        if window_is_present():
            raise RuntimeError("failed startup retained the nftables probe window")
        if worker.active is not None and not recycle_requested.is_set():
            raise RuntimeError("uncertain Firefox cleanup retained the lease without requesting container recycle")
        tracker_observed = bool(probes and probes[-1].tracker_attempts)
        if args.case == "stale-active-cache" and not tracker_observed:
            raise RuntimeError("worker opened its real probe but the controlled tracker did not reach its listener")
        if args.case == "inactive-cache" and probes:
            raise RuntimeError("worker opened a probe despite failing the inactive-addon cache gate")
        print(json.dumps({
            "case": args.case,
            "workerStart": "rejected",
            "addonActiveAtCacheGate": args.case == "stale-active-cache",
            "extensionAvailableToFirefox": False,
            "staleEasyListCachePresent": True,
            "trackerListenerObserved": tracker_observed,
            "controller": "real-http-to-nft",
            "rejection": rejection,
            "leaseRetainedFailClosed": worker.active is not None,
            "containerRecycleRequested": recycle_requested.is_set(),
            "probeWindowRetained": False,
        }, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
