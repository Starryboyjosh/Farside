"""One-shot behavioral readiness probe for the managed uBlock process."""

from __future__ import annotations

import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from urllib.parse import parse_qs, urlsplit

from probe_contract import (MAX_TRACKER_ATTEMPTS, PROBE_RETRY_INTERVAL_MILLISECONDS,
                            READINESS_TIMEOUT_SECONDS)


TRACKER_HOST = "stargate-farside-filter-probe.google.com"
TRACKER_ADDRESS = "127.0.0.1"
TRANSPORT_WITNESS_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff\x21"
    b"\xf9\x04\x01\x00\x00\x00\x00\x2c\x00\x00\x00\x00\x01\x00"
    b"\x01\x00\x00\x02\x02D\x01\x00;"
)


def require_loopback_resolution(host: str) -> None:
    addresses = {ip_address(item[4][0]) for item in socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)}
    if addresses != {ip_address(TRACKER_ADDRESS)}:
        raise RuntimeError("readiness probe hostname does not resolve only to its listener")


class UBlockReadinessProbe:
    """Serve a nonce-bound page that requires a live allowed request and blocked tracker request."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 80):
        self.nonce = secrets.token_hex(24)
        self.page_loaded = threading.Event()
        self.control_loaded = threading.Event()
        self.ready = threading.Event()
        self.tracker_attempts: set[int] = set()
        self.reported_loaded_attempts: set[int] = set()
        self.blocked_attempts: set[int] = set()
        self.first_blocked_attempt: int | None = None
        self._lock = threading.Lock()
        self._started = False
        probe = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                prefix = f"/{probe.nonce}"
                if parsed.path == prefix:
                    probe.page_loaded.set()
                    self._send(200, "text/html; charset=utf-8", probe._page().encode())
                elif parsed.path == f"{prefix}/witness.gif":
                    probe.control_loaded.set()
                    self._send(200, "image/gif", TRANSPORT_WITNESS_GIF)
                elif parsed.path == "/pagead/landing":
                    query = parse_qs(parsed.query)
                    try:
                        attempt = int(query.get("attempt", [""])[0])
                    except ValueError:
                        self.send_error(400)
                        return
                    if query.get("nonce", [""])[0] != probe.nonce or not 0 <= attempt < MAX_TRACKER_ATTEMPTS:
                        self.send_error(400)
                        return
                    with probe._lock:
                        probe.tracker_attempts.add(attempt)
                    self._send(200, "application/javascript", b"window.farsideTrackerLoaded=true;")
                elif parsed.path == f"{prefix}/result":
                    query = parse_qs(parsed.query)
                    state = query.get("state", [""])[0]
                    try:
                        attempt = int(query.get("attempt", [""])[0])
                    except ValueError:
                        self.send_error(400)
                        return
                    with probe._lock:
                        tracker_reached = attempt in probe.tracker_attempts
                        if state == "loaded" and 0 <= attempt < MAX_TRACKER_ATTEMPTS:
                            probe.reported_loaded_attempts.add(attempt)
                        if (state == "blocked" and 0 <= attempt < MAX_TRACKER_ATTEMPTS
                                and not tracker_reached and probe.control_loaded.is_set()):
                            probe.blocked_attempts.add(attempt)
                            if probe.first_blocked_attempt is None:
                                probe.first_blocked_attempt = attempt
                            probe.ready.set()
                    self._send(204, "text/plain", b"")
                else:
                    self.send_error(404)

            def _send(self, status: int, content_type: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name="farside-ublock-probe", daemon=True)

    def _page(self) -> str:
        # The allowed image and blocked script use the same hostname, scheme,
        # port, and resolver path. EasyList targets Google's pagead landing path.
        return f"""<!doctype html><meta charset=utf-8><title>Starting browser</title>
<script>
const nonce='/'+{self.nonce!r};
let blocked=false;
function report(state,attempt){{if(state==='blocked') blocked=true;fetch(nonce+'/result?state='+state+'&attempt='+attempt,{{cache:'no-store'}}).catch(()=>{{}});}}
let attempt=0;
function probe(){{
  if(blocked||attempt>={MAX_TRACKER_ATTEMPTS}) return;
  const current=attempt++, node=document.createElement('script');
  node.onload=()=>{{report('loaded',current);setTimeout(probe,{PROBE_RETRY_INTERVAL_MILLISECONDS});}};
  node.onerror=()=>{{report('blocked',current);}};
  node.src='http://{TRACKER_HOST}/pagead/landing?nonce='+{self.nonce!r}+'&attempt='+current;
  document.head.appendChild(node);
}}
const witness=new Image();
witness.onload=()=>setTimeout(probe,100);
witness.src='http://{TRACKER_HOST}/'+{self.nonce!r}+'/witness.gif';
</script>"""

    def start(self) -> str:
        require_loopback_resolution(TRACKER_HOST)
        self.thread.start()
        self._started = True
        return f"http://127.0.0.1:{self.server.server_address[1]}/{self.nonce}"

    def wait(self, process_alive, pid: int, *, timeout: float = 42.0) -> None:
        import time

        deadline = time.monotonic() + min(timeout, READINESS_TIMEOUT_SECONDS)
        while time.monotonic() < deadline:
            if not process_alive(pid):
                raise RuntimeError("Firefox exited during uBlock readiness probe")
            if self.ready.wait(0.1):
                if not process_alive(pid):
                    raise RuntimeError("Firefox exited before the uBlock readiness probe completed")
                return
        raise RuntimeError(
            "uBlock did not block the controlled tracker request "
            f"(page_loaded={self.page_loaded.is_set()}, control_loaded={self.control_loaded.is_set()}, "
            f"tracker_requests={len(self.tracker_attempts)})"
        )

    def close(self) -> None:
        if self._started:
            self.server.shutdown()
        self.server.server_close()
        if self._started and self.thread.is_alive():
            self.thread.join(timeout=2)

