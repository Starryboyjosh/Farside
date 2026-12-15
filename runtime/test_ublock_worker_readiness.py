#!/usr/bin/env python3
"""Run the production worker start path with Firefox in a disposable container."""

from __future__ import annotations

import json
import argparse
import os
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from ublock_test_display import authenticated_display

sys.path.insert(0, "/")
from ublock_readiness import TRACKER_HOST, require_loopback_resolution  # noqa: E402
from session_worker import SessionWorker, WorkerError  # noqa: E402


USER_ID = "a" * 64
SESSION_ID = "b" * 32
STREAM_TOKEN = "c" * 43


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expect-filter-gate-failure",
        action="store_true",
        help="expect worker startup to fail closed when the managed uBlock add-on is unavailable",
    )
    parser.add_argument(
        "--real-egress-window",
        action="store_true",
        help="exercise the real nft controller for the production loopback probe window",
    )
    parser.add_argument(
        "--display",
        default=":99",
        help="X display used by the disposable Firefox process (default: :99)",
    )
    parser.add_argument(
        "--mode",
        choices=("persistent", "private"),
        default="persistent",
        help="profile mode used by the authenticated production UI (default: persistent)",
    )
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run as root in the disposable browser container")
    require_loopback_resolution(TRACKER_HOST)
    with authenticated_display(args.display):
        run_probe(args)


def run_probe(args: argparse.Namespace) -> None:
    worker = None
    controller = None
    controller_thread = None
    window_events: list[bool] = []
    try:
        # The user's Firefox profile path becomes a Unix socket path under
        # ``.fs/t``. Keep the disposable root short enough for AF_UNIX limits.
        with tempfile.TemporaryDirectory(prefix="u-", dir="/t") as directory:
            root = Path(directory)
            if args.real_egress_window:
                sys.path.insert(0, "/usr/local/bin")
                from egress_control import CONTROL_HOST, CONTROL_PORT, ControlServer, NftWindow

                subprocess.run(["nft", "-f", "/etc/farside/egress.nft"], check=True, timeout=5)
                controller = ControlServer((CONTROL_HOST, CONTROL_PORT), NftWindow())
                controller_thread = threading.Thread(target=controller.serve_forever, daemon=True)
                controller_thread.start()
            worker = SessionWorker(
                str(root / "worker.sock"), str(root / "store"), broker_uid=0,
                restart_stream=lambda **_kwargs: None,
                stream_token_ready=lambda _token: True,
                # This one-shot container exits immediately after the probe;
                # group shutdown is separately covered by the runtime lifecycle tests.
                stop_firefox=lambda _pid=None: None,
                manage_ownership=True,
            )
            # The isolated --network none test has no external sidecar. All
            # other startup work is the production worker implementation.
            if args.real_egress_window:
                def real_probe_window(enable: bool) -> None:
                    window_events.append(enable)
                    request = urllib.request.Request(
                        f"http://{CONTROL_HOST}:{CONTROL_PORT}/probe-window",
                        data=b"{}" if enable else None,
                        headers={"Content-Type": "application/json"},
                        method="POST" if enable else "DELETE",
                    )
                    with urllib.request.urlopen(request, timeout=3) as response:
                        if response.status != 200:
                            raise RuntimeError("real nft probe-window controller rejected the request")

                worker._probe_window = real_probe_window
            else:
                worker._probe_window = lambda enable: window_events.append(enable)
            start_request = {"op": "start", "sessionId": SESSION_ID, "userId": USER_ID,
                             "mode": "persistent" if args.expect_filter_gate_failure else args.mode,
                             "streamToken": STREAM_TOKEN}
            if args.expect_filter_gate_failure:
                try:
                    worker.handle(start_request)
                except WorkerError as exc:
                    if str(exc) != "uBlock filter initialization did not complete":
                        raise RuntimeError(f"worker failed for an unexpected reason: {exc}") from exc
                else:
                    raise RuntimeError("worker started even though the managed uBlock add-on was unavailable")
                if worker.active is not None or window_events:
                    raise RuntimeError("failed startup retained a lease or opened the temporary egress window")
                profile = root / "store" / "profiles" / "users" / USER_ID
                inventory_path = profile / "extensions.json"
                if inventory_path.exists():
                    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
                    addons = inventory.get("addons", []) if isinstance(inventory, dict) else []
                    addon = next((item for item in addons if isinstance(item, dict)
                                  and item.get("id") == "uBlock0@raymondhill.net"), None)
                    if addon and addon.get("active") is True:
                        raise RuntimeError("negative control unexpectedly activated uBlock Origin")
                print(json.dumps({"workerStart": "rejected", "reason": "uBlock filter initialization did not complete",
                                  "addonActive": False, "leaseRetained": False,
                                  "probeWindowEvents": window_events}, sort_keys=True))
                return

            response = worker.handle(start_request)
            if not response.get("started") or window_events != [True, False]:
                raise RuntimeError("worker did not finish and close its probe window")
            profile = Path(worker.active["profile"])
            inventory = json.loads((profile / "extensions.json").read_text(encoding="utf-8"))
            addon = next(item for item in inventory["addons"] if item.get("id") == "uBlock0@raymondhill.net")
            if addon.get("active") is not True or addon.get("signedState") not in (1, 2):
                raise RuntimeError("managed signed uBlock Origin is not active")
            print(json.dumps({"workerStart": response, "addon": {
                key: addon.get(key) for key in ("id", "version", "active", "signedState")},
                "probeWindowEvents": window_events}, sort_keys=True))
            worker.handle({"op": "stop", "sessionId": SESSION_ID})
            worker = None
    finally:
        if worker is not None and worker.active is not None:
            try:
                worker.handle({"op": "stop", "sessionId": SESSION_ID})
            except Exception:
                pass
        if controller is not None:
            controller.shutdown()
            controller.server_close()
        if controller_thread is not None:
            controller_thread.join(timeout=2)


if __name__ == "__main__":
    main()
