#!/usr/bin/env python3
"""Root-only control API for Farside's temporary loopback probe window.

The service is deliberately small and fixed-operation.  It listens only on
loopback in the egress sidecar's shared network namespace and changes one
hard-coded nftables set element.  The browser's UID is denied access to this
port by ``runtime/egress.nft``.  Because this is an AF_INET listener, process
credentials are enforced by that nft output rule rather than by Unix peer
credentials.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import http.server
import os
import subprocess
import sys
from urllib.parse import urlsplit

from probe_contract import PROBE_WINDOW_TIMEOUT_SECONDS


CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 3031
CONTROL_PATH = "/probe-window"
WINDOW_ADDRESS = "127.0.0.1"
WINDOW_PORT = 80
WINDOW_TIMEOUT_SECONDS = PROBE_WINDOW_TIMEOUT_SECONDS
WINDOW_TIMEOUT = f"{WINDOW_TIMEOUT_SECONDS}s"
TABLE_FAMILY = "inet"
TABLE_NAME = "farside_egress"
SET_NAME = "browser_loopback_window"
# SessionWorker sends an explicit empty JSON object for enable.  DELETE has no
# body; both forms are fixed and bounded, with no caller-controlled nft data.
MAX_BODY_BYTES = 2
NFT_TIMEOUT_SECONDS = 3.0


class NftCommandError(RuntimeError):
    """Raised when nftables could not apply the fixed operation."""


@dataclass(frozen=True)
class NftResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


def nft_argv(operation: str) -> list[str]:
    """Return the complete argv for one fixed set operation.

    Keeping this builder pure makes it difficult to accidentally add an API
    parameter to an nft command and gives tests an exact command contract.
    """
    if operation == "enable":
        return [
            "nft", "add", "element", TABLE_FAMILY, TABLE_NAME, SET_NAME,
            "{", WINDOW_ADDRESS, ".", str(WINDOW_PORT), "timeout", WINDOW_TIMEOUT, "}",
        ]
    if operation == "refresh":
        return [
            "nft", "delete", "element", TABLE_FAMILY, TABLE_NAME, SET_NAME,
            "{", WINDOW_ADDRESS, ".", str(WINDOW_PORT), "}",
        ]
    if operation == "disable":
        argv = [
            "nft", "delete", "element", TABLE_FAMILY, TABLE_NAME, SET_NAME,
            "{", WINDOW_ADDRESS, ".", str(WINDOW_PORT),
        ]
        argv.append("}")
        return argv
    raise ValueError("unsupported nft operation")


def _already_satisfied(operation: str, result: NftResult) -> bool:
    """Recognize nft's idempotent already-present/already-absent failures."""
    diagnostic = f"{result.stdout}\n{result.stderr}".casefold()
    if operation == "enable":
        return "file exists" in diagnostic or "already exists" in diagnostic
    if operation == "disable":
        return (
            "no such file or directory" in diagnostic
            or "does not exist" in diagnostic
            or "not found" in diagnostic
        )
    return False


class NftWindow:
    """Apply the only nftables mutations exposed by the local API."""

    def __init__(self, runner=None, *, timeout: float = NFT_TIMEOUT_SECONDS):
        self._runner = runner or self._run
        self.timeout = timeout

    def _run(self, argv: list[str]) -> NftResult:
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise NftCommandError("nftables command could not be executed") from exc
        return NftResult(result.returncode, result.stdout, result.stderr)

    def _invoke(self, operation: str) -> NftResult:
        # The injected runner is used by unit tests; production receives the
        # fixed argv above and never a value derived from HTTP input.
        result = self._runner(nft_argv(operation))
        if not isinstance(result, NftResult):
            # Permit a subprocess.CompletedProcess-like test double without
            # weakening the production command contract.
            result = NftResult(
                int(getattr(result, "returncode", 1)),
                str(getattr(result, "stdout", "") or ""),
                str(getattr(result, "stderr", "") or ""),
            )
        return result

    def enable(self) -> None:
        result = self._invoke("enable")
        if result.returncode == 0:
            return
        if _already_satisfied("enable", result):
            # nft has no replace-element command. Remove the fixed tuple,
            # then add it again so retries get a full lease. This brief gap is
            # fail closed; the local HTTP server serializes these operations.
            refreshed = self._invoke("refresh")
            if refreshed.returncode != 0 and not _already_satisfied("disable", refreshed):
                raise NftCommandError("nftables could not refresh the probe window")
            renewed = self._invoke("enable")
            if renewed.returncode == 0:
                return
        raise NftCommandError("nftables could not enable the probe window")

    def disable(self) -> None:
        result = self._invoke("disable")
        if result.returncode == 0 or _already_satisfied("disable", result):
            return
        raise NftCommandError("nftables could not disable the probe window")


def validate_request(method: str, target: str, body: bytes) -> str:
    """Validate a request and return ``enable`` or ``disable``.

    This function is intentionally independent of the HTTP server so request
    shape can be tested without opening a listening socket.  Root-only access
    is enforced by the egress nft output chain: UID 0 is allowed to this port,
    while UID 911 and all other loopback callers hit a drop rule.
    """
    try:
        parsed = urlsplit(target)
    except ValueError as exc:
        raise RequestError(400, "malformed request target") from exc
    if parsed.path != CONTROL_PATH or parsed.query or parsed.fragment:
        raise RequestError(404, "unknown control endpoint")
    if method == "POST":
        operation = "enable"
    elif method == "DELETE":
        operation = "disable"
    else:
        raise RequestError(405, "method is not supported", allow="POST, DELETE")
    if len(body) > MAX_BODY_BYTES:
        raise RequestError(400, "request body is too large")
    if operation == "enable" and body not in {b"", b"{}"}:
        raise RequestError(400, "enable request body must be {}")
    if operation == "disable" and body:
        raise RequestError(400, "disable request body must be empty")
    return operation


class RequestError(Exception):
    def __init__(self, status: int, message: str, *, allow: str | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.allow = allow


class ControlHandler(http.server.BaseHTTPRequestHandler):
    """HTTP adapter for the fixed request validator and nft window."""

    server_version = "FarsideEgressControl/1"
    protocol_version = "HTTP/1.0"

    @property
    def window(self) -> NftWindow:
        return self.server.window  # type: ignore[attr-defined]

    def _read_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            if self.headers.get("Transfer-Encoding"):
                raise RequestError(400, "request body framing is not supported")
            return b""
        try:
            length = int(raw_length, 10)
        except ValueError as exc:
            raise RequestError(400, "invalid content length") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise RequestError(400, "request body must be empty")
        return self.rfile.read(length)

    def _respond_error(self, error: RequestError | NftCommandError) -> None:
        status = error.status if isinstance(error, RequestError) else 503
        message = error.message if isinstance(error, RequestError) else str(error)
        self.send_response(status)
        if isinstance(error, RequestError) and error.allow:
            self.send_header("Allow", error.allow)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        body = (message + "\n").encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self) -> None:
        try:
            body = self._read_body()
            operation = validate_request(self.command, self.path, body)
            getattr(self.window, operation)()
        except (RequestError, NftCommandError) as exc:
            self._respond_error(exc)
            return
        body = b'{"ok":true}\n'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def do_DELETE(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def do_PUT(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def do_PATCH(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib handler API
        self._dispatch()

    def log_message(self, _format: str, *_args: object) -> None:
        # The sidecar's normal container log is intentionally quiet.  Failed
        # requests still receive an explicit HTTP status to the caller.
        return


class ControlServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, address: tuple[str, int], window: NftWindow):
        self.window = window
        super().__init__(address, ControlHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=CONTROL_HOST)
    parser.add_argument("--port", type=int, default=CONTROL_PORT)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print("egress control service must run as root", file=sys.stderr)
        return 1
    if args.host != CONTROL_HOST or args.port != CONTROL_PORT:
        print("egress control service address is fixed", file=sys.stderr)
        return 1
    server = ControlServer((CONTROL_HOST, CONTROL_PORT), NftWindow())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
