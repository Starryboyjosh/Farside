#!/usr/bin/env python3
"""Test-image-only worker wrapper that exposes bounded startup failure reasons."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "/usr/local/bin")
from session_worker import SessionWorker  # noqa: E402


reply = SessionWorker._reply
wait_for_filter_decision = SessionWorker._wait_for_live_filter_decision
navigate_firefox = SessionWorker._navigate_firefox


def diagnostic_filter_decision(self, probe, firefox_pid, deadline):
    diagnostic_timeout = float(os.environ.get("FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT", "110"))
    if not 1 <= diagnostic_timeout <= 110:
        raise RuntimeError("test-only probe timeout must be between 1 and 110 seconds")
    effective_deadline = min(deadline, time.monotonic() + diagnostic_timeout)
    print(f"ephemeral Firefox uBlock probe started: timeout={diagnostic_timeout:g}s, pid={firefox_pid}",
          file=sys.stderr, flush=True)
    try:
        result = wait_for_filter_decision(self, probe, firefox_pid, effective_deadline)
        print("ephemeral Firefox uBlock probe passed: " + json.dumps({
            "trackerRequestsReachedListener": len(probe.tracker_attempts),
            "loadedReports": len(probe.reported_loaded_attempts),
            "blockedAttempts": sorted(probe.blocked_attempts),
            "firstBlockedAttempt": probe.first_blocked_attempt,
        }, sort_keys=True),
              file=sys.stderr, flush=True)
        return result
    except Exception as exc:
        print(f"ephemeral Firefox uBlock probe did not pass: {type(exc).__name__}: {str(exc)[:180]}",
              file=sys.stderr, flush=True)
        try:
            listeners = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True,
                                        check=False, timeout=3).stdout.splitlines()
            connections = subprocess.run(["ss", "-tnp"], capture_output=True, text=True,
                                         check=False, timeout=3).stdout.splitlines()
            print("ephemeral Firefox failure TCP snapshot: " + json.dumps({
                "listeners": listeners[:40], "connections": connections[:40],
            }, sort_keys=True), file=sys.stderr, flush=True)
        except (OSError, subprocess.SubprocessError) as snapshot_error:
            print(f"ephemeral Firefox failure TCP snapshot unavailable: {type(snapshot_error).__name__}",
                  file=sys.stderr, flush=True)
        print("ephemeral Firefox uBlock probe counts: " + json.dumps({
            "trackerRequestsReachedListener": len(probe.tracker_attempts),
            "loadedReports": len(probe.reported_loaded_attempts),
            "blockedAttempts": sorted(probe.blocked_attempts),
            "firstBlockedAttempt": probe.first_blocked_attempt,
        }, sort_keys=True), file=sys.stderr, flush=True)
        active = self.active if isinstance(self.active, dict) else {}
        profile = Path(str(active.get("profile", "/farside-data/missing-profile")))
        details = {"profileExists": profile.is_dir()}
        try:
            firefox_environment = {}
            for item in Path(f"/proc/{firefox_pid}/environ").read_bytes().split(b"\0"):
                key, separator, value = item.partition(b"=")
                if separator and (key.startswith((b"MOZ_", b"XDG_"))
                                  or key in {b"HOME", b"DISPLAY", b"TMPDIR"}):
                    firefox_environment[key.decode("ascii", "replace")] = value.decode("utf-8", "replace")[:240]
            details["firefoxEnvironment"] = firefox_environment
        except OSError:
            details["firefoxEnvironment"] = "unavailable"
        try:
            inventory = json.loads((profile / "extensions.json").read_text(encoding="utf-8"))
            addon = next((item for item in inventory.get("addons", [])
                          if item.get("id") == "uBlock0@raymondhill.net"), None)
            details["addon"] = ({key: addon.get(key) for key in
                                  ("id", "version", "active", "userDisabled", "appDisabled", "signedState")}
                                 if isinstance(addon, dict) else None)
            prefs = (profile / "prefs.js").read_text(encoding="utf-8", errors="replace")
            details["extensionPrefs"] = [line[:320] for line in prefs.splitlines()
                                         if "extensions.webextensions" in line or "extensions.ublock" in line.lower()][:20]
            match = re.search(r'^user_pref\("extensions\.webextensions\.uuids",\s*(.+)\);$',
                              prefs, re.MULTILINE)
            uuids = json.loads(json.loads(match.group(1))) if match else {}
            extension_uuid = uuids.get("uBlock0@raymondhill.net")
            idb = profile / "storage" / "default" / f"moz-extension+++{extension_uuid}" / "idb"
            entries = []
            marker = False
            scanned = 0
            for path in idb.iterdir():
                if path.suffix != ".sqlite" or len(entries) >= 512 or scanned >= 4 * 1024 * 1024:
                    continue
                size = path.stat().st_size
                entries.append({"name": path.name[:100], "size": size})
                if size <= 2 * 1024 * 1024 and size + scanned <= 4 * 1024 * 1024:
                    content = path.read_bytes()
                    scanned += len(content)
                    marker |= b"easylist" in content.lower()
            details["filterCache"] = {"directoryExists": idb.is_dir(), "sqlite": entries,
                                      "scannedBytes": scanned, "easylistMarker": marker}
            for cache_path in idb.glob("*.sqlite"):
                try:
                    database = sqlite3.connect(f"file:{cache_path}?mode=ro", uri=True, timeout=0.5)
                    rows = database.execute("SELECT key, data FROM object_data LIMIT 512").fetchall()
                    cache_records = []
                    for key, value in rows:
                        key_text = bytes(key).decode("utf-8", "replace")[:100]
                        contents = bytes(value)
                        cache_records.append({"key": key_text, "bytes": len(contents),
                                              "hasEasyList": b"easylist" in contents.lower(),
                                              "hasProbeRule": b"google.com/pagead/landing" in contents.lower()})
                    database.close()
                    details["filterCache"]["records"] = cache_records
                    break
                except (OSError, sqlite3.Error):
                    continue
        except Exception as exc:
            details["diagnosticError"] = type(exc).__name__
        print("ephemeral Firefox uBlock state: " + json.dumps(details, sort_keys=True),
              file=sys.stderr, flush=True)
        raise


SessionWorker._wait_for_live_filter_decision = diagnostic_filter_decision


def diagnostic_navigate_firefox(self, address):
    print(f"ephemeral Firefox navigation target: {address[:160]}", file=sys.stderr, flush=True)
    if address.startswith("http://127.0.0.1:"):
        try:
            listeners = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True,
                                        check=False, timeout=3).stdout.splitlines()
            connections = subprocess.run(["ss", "-tnp"], capture_output=True, text=True,
                                         check=False, timeout=3).stdout.splitlines()
            print("ephemeral Firefox pre-probe TCP snapshot: " + json.dumps({
                "listeners": listeners[:40], "connections": connections[:40],
            }, sort_keys=True), file=sys.stderr, flush=True)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"ephemeral Firefox TCP snapshot unavailable: {type(exc).__name__}",
                  file=sys.stderr, flush=True)
        windows = subprocess.run(["/usr/bin/xdotool", "search", "--onlyvisible", "--class", "firefox"],
                                 capture_output=True, text=True, check=False, timeout=3).stdout.split()
        candidates = []
        for window in windows[:16]:
            result = subprocess.run(["/usr/bin/xdotool", "getwindowpid", window],
                                    capture_output=True, text=True, check=False, timeout=3)
            try:
                pid = int(result.stdout.strip())
                raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
                fields = raw[raw.rfind(")") + 2:].split()
                command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(
                    "utf-8", errors="replace")[:240]
                candidates.append({"window": window, "pid": pid, "processGroup": int(fields[2]),
                                   "sessionId": int(fields[3]), "command": command})
            except (OSError, ValueError, IndexError):
                candidates.append({"window": window, "pidUnavailable": True})
        active = self.active if isinstance(self.active, dict) else {}
        print("ephemeral Firefox probe windows: " + json.dumps({
            "workerPid": active.get("firefoxPid"), "candidates": candidates,
        }, sort_keys=True), file=sys.stderr, flush=True)
    return navigate_firefox(self, address)


SessionWorker._navigate_firefox = diagnostic_navigate_firefox


def diagnostic_reply(connection, result):
    if result.get("ok") is False:
        reason = str(result.get("error", "unknown"))[:240]
        print(f"ephemeral stream smoke worker rejection: {reason}", file=sys.stderr, flush=True)
    elif result.get("started") is True:
        print("ephemeral stream smoke worker accepted the browser session", file=sys.stderr, flush=True)
    reply(connection, result)


SessionWorker._reply = staticmethod(diagnostic_reply)

parser = argparse.ArgumentParser()
parser.add_argument("--socket", default="/run/farside/session.sock")
parser.add_argument("--profile-root", default="/farside-data")
parser.add_argument("--broker-uid", type=int, default=10001)
parser.add_argument("--browser-uid", type=int, default=911)
parser.add_argument("--browser-gid", type=int, default=911)
parser.add_argument("--container-generation-file")
args = parser.parse_args()
if __import__("os").geteuid() != 0:
    raise SystemExit("session worker must run as container root to enforce profile ownership")
safe_env_prefixes = ("DISPLAY", "HOME", "XDG_", "MOZ_", "GTK_", "GDK_", "DBUS_", "LANG", "LC_",
                     "XAUTHORITY", "LD_", "PATH", "TMPDIR", "PULSE_", "PIXELFLUX_", "DISABLE_DRI3")
safe_env = {
    key: value[:180]
    for key, value in os.environ.items()
    if key.startswith(safe_env_prefixes)
    and not any(marker in key.upper() for marker in ("TOKEN", "PASSWORD", "SECRET", "KEY"))
}
print("ephemeral Firefox worker environment: " + json.dumps(safe_env, sort_keys=True),
      file=sys.stderr, flush=True)
SessionWorker(args.socket, args.profile_root, broker_uid=args.broker_uid,
              browser_uid=args.browser_uid, browser_gid=args.browser_gid,
              container_generation_file=args.container_generation_file).serve_forever()
