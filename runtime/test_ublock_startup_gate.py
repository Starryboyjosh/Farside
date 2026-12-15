#!/usr/bin/env python3
"""Exercise the real worker launch gate and uBlock filter in a disposable image.

Run as root in farside/firefox:local with --network none, loopback-only host
aliases, and read-only mounts for this file plus session_worker.py/profile_store.py.
Firefox itself is launched by SessionWorker, dropped to UID 911, and confined by
the production Landlock policy.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ublock_test_display import authenticated_display

sys.path.insert(0, "/")
from session_worker import SessionWorker, WorkerError, wait_for_ublock_filter_cache  # noqa: E402


TRACKER_HOST = "stargate-farside-filter-probe.google.com"
USER_ID = "a" * 64
SESSION_ID = "b" * 32


def require_loopback(host: str) -> None:
    addresses = {ip_address(item[4][0]) for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    if not addresses or not all(address.is_loopback for address in addresses):
        raise RuntimeError(f"{host} must resolve only to loopback")


def addon_state(profile: Path) -> dict[str, object]:
    inventory = json.loads((profile / "extensions.json").read_text(encoding="utf-8"))
    addon = next(item for item in inventory["addons"] if item.get("id") == "uBlock0@raymondhill.net")
    if addon.get("active") is not True or addon.get("signedState") not in (1, 2):
        raise RuntimeError("managed signed uBlock Origin is not active")
    return {key: addon.get(key) for key in ("id", "version", "active", "signedState")}


def optional_addon_state(profile: Path) -> dict[str, object]:
    inventory_path = profile / "extensions.json"
    if not inventory_path.exists():
        return {"present": False, "active": False}
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    addons = inventory.get("addons", []) if isinstance(inventory, dict) else []
    addon = next((item for item in addons if isinstance(item, dict)
                  and item.get("id") == "uBlock0@raymondhill.net"), None)
    if addon is None:
        return {"present": False, "active": False}
    return {"present": True, "active": addon.get("active") is True,
            "signedState": addon.get("signedState")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expect-tracker-loaded",
        action="store_true",
        help="negative control: expect the controlled tracker script to load with uBlock unavailable",
    )
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run as root so the worker can launch Firefox as UID 911")
    require_loopback(TRACKER_HOST)
    nonce = secrets.token_hex(24)

    requests_received: list[str] = []
    tracker_attempts: set[int] = set()
    blocked_tracker_attempts: set[int] = set()
    outcomes: dict[str, str] = {}
    complete = threading.Event()
    page_html = ""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == f"/{nonce}":
                body = page_html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path == "/pagead/landing":
                name = "tracker"
                query = parse_qs(parsed.query)
                try:
                    attempt = int(query.get("attempt", [""])[0])
                except ValueError:
                    self.send_error(400)
                    return
                if query.get("nonce") != [nonce] or not 0 <= attempt < 120:
                    self.send_error(400)
                    return
                requests_received.append(name)
                tracker_attempts.add(attempt)
                body = f"window.{name}Loaded = true;".encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path == f"/{nonce}/witness.gif":
                name = "control"
                requests_received.append(name)
                body = f"window.{name}Loaded = true;".encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path == "/result":
                query = parse_qs(parsed.query)
                name = query.get("resource", [""])[0]
                state = query.get("state", [""])[0]
                if name in {"tracker", "control"} and state in {"loaded", "blocked"}:
                    outcomes[name] = state
                    try:
                        attempt = int(query.get("attempt", [""])[0])
                    except ValueError:
                        attempt = -1
                    if name == "tracker" and state == "blocked" and attempt not in tracker_attempts:
                        blocked_tracker_attempts.add(attempt)
                    tracker_loaded_control = (
                        args.expect_tracker_loaded and outcomes.get("tracker") == "loaded"
                    )
                    if (outcomes.get("control") == "loaded"
                            and (tracker_loaded_control or blocked_tracker_attempts)):
                        complete.set()
                self.send_response(204)
                self.end_headers()
            else:
                self.send_error(404)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    http = ThreadingHTTPServer(("127.0.0.1", 80), Handler)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()
    worker: SessionWorker | None = None
    try:
        with ExitStack() as resources:
            # The user's Firefox profile path contains a Unix socket endpoint;
            # keep this disposable root short enough for AF_UNIX limits.
            directory = tempfile.mkdtemp(prefix="g-", dir="/t")
            cleanup_state = {"safe": True}

            def cleanup_profile() -> None:
                if cleanup_state["safe"]:
                    shutil.rmtree(directory)

            resources.callback(cleanup_profile)
            root = Path(directory)
            profile_root = root / "store"
            resources.enter_context(authenticated_display())
            worker = SessionWorker(
                str(root / "worker.sock"), str(profile_root), broker_uid=0,
                restart_stream=lambda **_kwargs: None, manage_ownership=True,
            )
            port = http.server_address[1]
            page_html = f"""<!doctype html><meta charset=utf-8><title>uBlock startup gate</title><script>
const callback = 'http://{TRACKER_HOST}:{port}/result?resource=';
function report(resource, state, attempt) {{
  new Image().src = callback + resource + '&state=' + state + '&attempt=' + attempt;
}}
let attempt = 0;
function probeTracker() {{
  if (attempt >= 120) return;
  const current = attempt++;
  const node = document.createElement('script');
  node.onload = () => {{ report('tracker', 'loaded', current); setTimeout(probeTracker, 250); }};
  node.onerror = () => {{ report('tracker', 'blocked', current); setTimeout(probeTracker, 250); }};
  node.src = 'http://{TRACKER_HOST}:{port}/pagead/landing?nonce={nonce}&attempt=' + current;
  document.head.appendChild(node);
}}
const witness = document.createElement('script');
witness.onload = () => {{ report('control', 'loaded', -1); setTimeout(probeTracker, 100); }};
witness.onerror = () => report('control', 'blocked', -1);
witness.src = 'http://{TRACKER_HOST}:{port}/{nonce}/witness.gif';
document.head.appendChild(witness);
</script>"""

            profile = worker._profile_for(USER_ID, "persistent", SESSION_ID)
            worker.active = {
                "sessionId": SESSION_ID,
                "userId": USER_ID,
                "mode": "persistent",
                "profile": str(profile),
                "firefoxPid": None,
                "firefoxStartTime": None,
                "streamToken": "c" * 43,
            }
            worker._write_active()
            pid = worker._launch_firefox(profile)
            worker.active["firefoxPid"] = pid
            worker._write_active()
            worker._authorize_firefox_launcher(pid)
            identity = worker._wait_for_firefox_identity(pid)
            worker.active["firefoxStartTime"] = identity["startTime"]
            worker._write_active()

            def stop_firefox_for_test() -> None:
                if identity is None:
                    cleanup_state["safe"] = False
                    print("Firefox cleanup is unverified; disposable container teardown will remove the test profile",
                          file=sys.stderr, flush=True)
                    return
                try:
                    worker._stop_firefox(pid, identity["startTime"])
                except WorkerError as exc:
                    cleanup_state["safe"] = False
                    print(f"Firefox cleanup is unverified ({exc}); disposable container teardown will remove the test profile",
                          file=sys.stderr, flush=True)

            resources.callback(stop_firefox_for_test)
            if identity is None:
                raise RuntimeError("worker could not verify Firefox identity")
            started = time.monotonic()
            if args.expect_tracker_loaded:
                time.sleep(1)
                addon = optional_addon_state(profile)
                if addon.get("active") is True:
                    raise RuntimeError("negative control unexpectedly activated uBlock Origin")
                print(json.dumps({"negativeControl": "uBlock unavailable", "addon": addon}, sort_keys=True))
            else:
                wait_for_ublock_filter_cache(profile, worker.process_alive, pid)
                addon = addon_state(profile)
                print(json.dumps({
                    "startupGateSeconds": round(time.monotonic() - started, 2),
                    "addon": addon,
                }, sort_keys=True))

            window_deadline = time.monotonic() + 10
            window_id = ""
            while time.monotonic() < window_deadline:
                result = subprocess.run(
                    ["/usr/bin/xdotool", "search", "--onlyvisible", "--class", "firefox"],
                    capture_output=True, text=True, timeout=5,
                )
                window_id = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
                if window_id:
                    break
                time.sleep(0.1)
            if not window_id:
                raise RuntimeError("Firefox window did not become available")
            subprocess.run(["/usr/bin/xdotool", "windowfocus", "--sync", window_id], check=True, timeout=5)
            subprocess.run(["/usr/bin/xdotool", "key", "ctrl+l"], check=True, timeout=5)
            subprocess.run(["/usr/bin/xdotool", "type", "--clearmodifiers", f"http://127.0.0.1:{port}/{nonce}"], check=True, timeout=5)
            subprocess.run(["/usr/bin/xdotool", "key", "Return"], check=True, timeout=5)

            if not complete.wait(timeout=35):
                raise RuntimeError(f"browser did not report both outcomes: received={requests_received}, events={outcomes}")
            snapshot = {"addon": addon_state(profile) if not args.expect_tracker_loaded else addon,
                        "requestsReceived": list(requests_received), "trackerAttempts": sorted(tracker_attempts),
                        "blockedTrackerAttempts": sorted(blocked_tracker_attempts),
                        "scriptEvents": dict(outcomes)}
            print(json.dumps(snapshot, sort_keys=True))
            if outcomes.get("control") != "loaded" or "control" not in requests_received:
                raise RuntimeError("allowed control request did not complete")
            if args.expect_tracker_loaded:
                if outcomes.get("tracker") != "loaded" or "tracker" not in requests_received:
                    raise RuntimeError("controlled tracker did not reach the listener without uBlock")
            elif outcomes.get("tracker") != "blocked":
                raise RuntimeError("startup gate released before uBlock blocked the controlled tracker")
        if args.expect_tracker_loaded:
            print("With uBlock unavailable, the controlled tracker request reached the test listener.")
        else:
            print("The production worker gate delayed browser readiness, the allowed request passed, and uBlock blocked the controlled tracker.")
    except WorkerError as exc:
        raise RuntimeError(f"production Firefox startup gate failed closed: {exc}") from exc
    finally:
        http.shutdown()
        http.server_close()
        http_thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
