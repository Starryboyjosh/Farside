#!/usr/bin/python3 -I
"""Firefox native-messaging host for the Farside tab snapshot extension.

Firefox starts this process with two arguments after the executable path:
the native-host manifest path and the exact WebExtension ID.  The latter is
checked before any message is accepted.  Accepted snapshots are minimized
and sent as one compact JSON line in a single Unix datagram to ``$HOME/.fs/t``.

This process deliberately never creates, opens, or writes a filesystem file.
The worker owns the datagram socket and is responsible for creating and
securing its parent directory before Firefox starts.
"""

from __future__ import annotations

import io
import ipaddress
import json
import os
import socket
import struct
import sys
from pathlib import Path
from typing import Any, BinaryIO, Mapping, Sequence
from urllib.parse import urlsplit


# Keep this value identical in manifest.json and native-messaging-host.json.
# It is intentionally stable so a signed XPI and the host authorization do
# not depend on a generated extension UUID.
EXPECTED_EXTENSION_ID = "tabs@farside.local"
NATIVE_HOST_NAME = "farside_tabs"

MAX_TABS = 128
MAX_HISTORY = 30
MAX_BOOKMARKS = 50
MAX_TAB_ID = 2**53 - 1
MAX_WINDOW_ID = 2**31 - 1
MAX_TITLE_BYTES = 256
MAX_URL_BYTES = 1024
MAX_MESSAGE_BYTES = 180_000
MAX_SOCKET_PATH_BYTES = 107  # Linux sockaddr_un.sun_path payload limit.


class HostError(Exception):
    """Base class for a rejected native-host request."""


class ProtocolError(HostError):
    """Raised for malformed native-messaging framing or JSON."""


class ValidationError(HostError):
    """Raised when a snapshot does not satisfy the narrow tab contract."""


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    """Read exactly *size* bytes, returning b"" only for clean EOF."""

    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if chunk is None:
            raise ProtocolError("native-messaging stream returned no data")
        if not isinstance(chunk, bytes):
            raise ProtocolError("native-messaging stream is not binary")
        if not chunk:
            if not chunks:
                return b""
            raise ProtocolError("truncated native-messaging frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream: BinaryIO) -> dict[str, Any] | None:
    """Read one Firefox native-messaging frame.

    Firefox prefixes each JSON message with a little-endian uint32 byte
    length.  Lengths are bounded before allocation/read and JSON constants
    such as NaN are rejected because they are not interoperable JSON.
    """

    header = _read_exact(stream, 4)
    if not header:
        return None
    if len(header) != 4:
        raise ProtocolError("truncated native-messaging length")
    (length,) = struct.unpack("<I", header)
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise ProtocolError("native-messaging frame exceeds the size limit")

    raw = _read_exact(stream, length)
    if len(raw) != length:
        raise ProtocolError("truncated native-messaging payload")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ProtocolError("native-messaging payload is not UTF-8") from exc
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (TypeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        raise ProtocolError("native-messaging payload is not JSON") from exc
    if not isinstance(value, dict):
        raise ProtocolError("native-messaging payload must be a JSON object")
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _utf8_size(value: str, field: str) -> int:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    try:
        encoded = value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValidationError(f"{field} is not valid UTF-8") from exc
    return len(encoded)


def _validate_text(value: Any, *, field: str, limit: int) -> str:
    size = _utf8_size(value, field)
    if size > limit:
        raise ValidationError(f"{field} exceeds {limit} UTF-8 bytes")
    # JSON escapes these bytes, but accepting them would make the line harder
    # to consume safely and does not correspond to a useful browser title or
    # URL.  DEL is rejected alongside C0 controls.
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ValidationError(f"{field} contains a control character")
    return value


def validate_url(value: Any) -> str:
    """Validate a tab URL without allowing credentials or local schemes."""

    value = _validate_text(value, field="url", limit=MAX_URL_BYTES)
    if value == "about:blank":
        return value
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ValidationError("url is malformed") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValidationError("url scheme is not allowed")
    if not parsed.netloc or parsed.hostname is None:
        raise ValidationError("http(s) url must include a hostname")
    # urlsplit exposes userinfo through username/password.  Reject it rather
    # than attempting to reconstruct a URL and risk retaining a credential in
    # a future parser edge case.
    if parsed.username is not None or parsed.password is not None:
        raise ValidationError("url credentials are not allowed")
    try:
        parsed.port
    except ValueError as exc:
        raise ValidationError("url contains an invalid port") from exc
    hostname = parsed.hostname.rstrip(".").casefold()
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        raise ValidationError("local network urls are not allowed")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValidationError("non-global IP urls are not allowed")
    return value


def _int_field(
    value: Any,
    *,
    field: str,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    # bool is an int subclass in Python, but is never a browser tab ID/index.
    if type(value) is not int:
        raise ValidationError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} exceeds its size limit")
    return value


def validate_snapshot(message: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and minimize one extension snapshot.

    Unknown top-level and tab fields are discarded.  Any malformed required
    field rejects the complete snapshot, so a hostile partial message cannot
    replace a worker's last known good snapshot.
    """

    expected_keys = {"type", "tabs", "history", "bookmarks", "historySupported", "bookmarksSupported", "libraryFresh"}
    if not isinstance(message, Mapping) or not expected_keys.issubset(message):
        raise ValidationError("snapshot must be an object")
    if message.get("type") != "snapshot":
        raise ValidationError("message type must be snapshot")
    tabs = message.get("tabs")
    if not isinstance(tabs, list):
        raise ValidationError("tabs must be an array")
    if len(tabs) > MAX_TABS:
        raise ValidationError("too many tabs")

    minimized_tabs: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    active_windows: set[int] = set()
    for candidate in tabs:
        if not isinstance(candidate, Mapping):
            raise ValidationError("each tab must be an object")
        tab_id = _int_field(candidate.get("id"), field="id", minimum=1, maximum=MAX_TAB_ID)
        window_id = _int_field(
            candidate.get("windowId"), field="windowId", minimum=1, maximum=MAX_WINDOW_ID
        )
        index = _int_field(
            candidate.get("index"), field="index", minimum=0, maximum=MAX_TABS - 1
        )
        active = candidate.get("active")
        if type(active) is not bool:
            raise ValidationError("active must be a boolean")
        if tab_id in seen_ids:
            raise ValidationError("tab IDs must be unique")
        if active and window_id in active_windows:
            raise ValidationError("each window may have one active tab")
        title = _validate_text(candidate.get("title"), field="title", limit=MAX_TITLE_BYTES)
        candidate_url = candidate.get("url")
        url_size = _utf8_size(candidate_url, "url")
        if url_size > MAX_URL_BYTES:
            raise ValidationError(f"url exceeds {MAX_URL_BYTES} UTF-8 bytes")
        try:
            url = validate_url(candidate_url)
        except ValidationError:
            # Redact a single unsafe or unsupported destination rather than
            # allowing one exceptional tab to suppress every tab snapshot.
            url = "about:blank"

        seen_ids.add(tab_id)
        if active:
            active_windows.add(window_id)
        minimized_tabs.append(
            {
                "id": tab_id,
                "windowId": window_id,
                "index": index,
                "active": active,
                "title": title,
                "url": url,
            }
        )

    def library_records(key: str, *, history: bool) -> list[dict[str, Any]]:
        records = message.get(key)
        limit = MAX_HISTORY if history else MAX_BOOKMARKS
        if not isinstance(records, list) or len(records) > limit:
            raise ValidationError(f"{key} exceeds its item limit")
        output = []
        for item in records:
            fields = {"title", "url", "lastVisitTime"} if history else {"title", "url"}
            if not isinstance(item, Mapping) or set(item) != fields:
                raise ValidationError(f"invalid {key} record")
            title = _validate_text(item.get("title"), field=f"{key} title", limit=MAX_TITLE_BYTES)
            raw_url = _validate_text(item.get("url"), field=f"{key} url", limit=MAX_URL_BYTES)
            try:
                url = validate_url(raw_url)
            except ValidationError:
                # A single legacy/private/special-use bookmark must not keep
                # the otherwise valid tab snapshot from reaching readiness.
                continue
            entry = {"title": title, "url": url}
            if history:
                visited = item.get("lastVisitTime")
                if type(visited) is not int or not 0 <= visited <= 2**53 - 1:
                    raise ValidationError("history timestamp is invalid")
                entry["lastVisitTime"] = visited
            output.append(entry)
        return output

    for key in ("historySupported", "bookmarksSupported", "historyFresh", "bookmarksFresh", "libraryFresh"):
        if type(message.get(key)) is not bool:
            raise ValidationError("Firefox library availability is invalid")
    expected_library_fresh = (message["historySupported"] or message["bookmarksSupported"]) and \
        (not message["historySupported"] or message["historyFresh"]) and \
        (not message["bookmarksSupported"] or message["bookmarksFresh"])
    if message["libraryFresh"] != expected_library_fresh:
        raise ValidationError("Firefox library freshness is inconsistent")
    return {"type": "snapshot", "tabs": minimized_tabs,
        "history": library_records("history", history=True),
        "bookmarks": library_records("bookmarks", history=False),
        "historySupported": message["historySupported"],
        "bookmarksSupported": message["bookmarksSupported"],
        "historyFresh": message["historyFresh"],
        "bookmarksFresh": message["bookmarksFresh"],
        "libraryFresh": message["libraryFresh"]}


def encode_snapshot(message: Mapping[str, Any]) -> bytes:
    """Return one bounded JSON line suitable for a Unix datagram."""

    minimized = validate_snapshot(message)
    try:
        encoded = json.dumps(
            minimized,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8") + b"\n"
    except (UnicodeEncodeError, TypeError, ValueError) as exc:
        raise ValidationError("snapshot cannot be encoded as UTF-8 JSON") from exc
    if len(encoded) > MAX_MESSAGE_BYTES:
        raise ValidationError("snapshot exceeds the datagram size limit")
    return encoded


def socket_path_from_environment(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    home = env.get("HOME")
    if not home:
        raise HostError("HOME is required for the native snapshot socket")
    path = Path(home) / ".fs" / "t"
    if not path.is_absolute():
        raise HostError("HOME must be an absolute path")
    path_text = os.fspath(path)
    if len(os.fsencode(path_text)) > MAX_SOCKET_PATH_BYTES:
        raise HostError("snapshot socket path is too long")
    return path_text


def send_snapshot(message: Mapping[str, Any], *, socket_path: str | None = None) -> int:
    """Send one validated snapshot datagram, returning its byte count."""

    payload = encode_snapshot(message)
    destination = socket_path or socket_path_from_environment()
    if not os.path.isabs(destination):
        raise HostError("snapshot socket path must be absolute")
    if len(os.fsencode(destination)) > MAX_SOCKET_PATH_BYTES:
        raise HostError("snapshot socket path is too long")
    # sendto() sends to the worker's already-bound socket.  It does not create
    # a socket path, so the host cannot create or modify profile files.
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sent = sender.sendto(payload, destination)
    if sent != len(payload):
        raise HostError("snapshot datagram was only partially sent")
    return sent


def verify_extension_id(argv: Sequence[str]) -> None:
    """Require Firefox's exact ``<manifest-path> <extension-id>`` arguments."""

    if len(argv) != 3 or argv[2] != EXPECTED_EXTENSION_ID:
        raise HostError("native host was not launched by the expected extension")


def process_stream(
    stream: BinaryIO,
    *,
    socket_path: str | None = None,
    error_stream: io.TextIOBase | None = None,
) -> int:
    """Process framed messages until clean EOF.

    Validation failures are reported and ignored so one malformed extension
    message cannot cause a valid later snapshot to be forwarded.  Framing
    failures terminate the stream because its next frame boundary is unknown.
    """

    errors = error_stream or sys.stderr
    while True:
        try:
            message = read_frame(stream)
        except ProtocolError as exc:
            print(f"farside tabs host: {exc}", file=errors)
            return 2
        if message is None:
            return 0
        try:
            send_snapshot(message, socket_path=socket_path)
        except ValidationError as exc:
            print(f"farside tabs host: rejected snapshot: {exc}", file=errors)
            continue
        except (HostError, OSError) as exc:
            print(f"farside tabs host: snapshot delivery failed: {exc}", file=errors)
            return 1


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    try:
        verify_extension_id(args)
    except HostError as exc:
        print(f"farside tabs host: {exc}", file=sys.stderr)
        return 2
    return process_stream(sys.stdin.buffer)


if __name__ == "__main__":
    raise SystemExit(main())
