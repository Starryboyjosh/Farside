#!/usr/bin/env python3
"""Validate the identity and Mozilla signature envelope of the packaged XPI.

Firefox remains responsible for cryptographic signature verification at
install time. This startup check rejects unsigned, wrong-ID, malformed,
unexpectedly permissioned, unpinned, or source-mismatched artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

EXPECTED_ID = "tabs@farside.local"
EXPECTED_PERMISSIONS = {"tabs", "history", "bookmarks", "nativeMessaging"}
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


def verify(path: str, source_dir: str, expected_sha256: str) -> None:
    if not SHA256_RE.fullmatch(expected_sha256):
        raise ValueError("expected SHA-256 must be 64 lowercase hexadecimal characters")
    with open(path, "rb") as xpi_file:
        metadata = os.fstat(xpi_file.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("signed XPI must be a regular file")
        if metadata.st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("signed XPI exceeds the compressed archive limit")
        xpi_bytes = xpi_file.read(MAX_ARCHIVE_BYTES + 1)
    if len(xpi_bytes) > MAX_ARCHIVE_BYTES:
        raise ValueError("signed XPI exceeds the compressed archive limit")
    if hashlib.sha256(xpi_bytes).hexdigest() != expected_sha256:
        raise ValueError("signed XPI checksum does not match the deployment pin")
    source = Path(source_dir)
    expected_files = {name: (source / name).read_bytes() for name in ("manifest.json", "background.js")}
    with zipfile.ZipFile(io.BytesIO(xpi_bytes)) as archive:
        members = archive.infolist()
        names = [member.filename for member in members]
        if len(names) != len(set(names)):
            raise ValueError("signed XPI contains duplicate paths")
        total = 0
        for member in members:
            candidate = PurePosixPath(member.filename)
            mode = (member.external_attr >> 16) & 0xFFFF
            if candidate.is_absolute() or ".." in candidate.parts or "\\" in member.filename:
                raise ValueError("signed XPI contains an unsafe archive path")
            if stat.S_ISLNK(mode):
                raise ValueError("signed XPI contains a symbolic link")
            if member.file_size > MAX_MEMBER_BYTES:
                raise ValueError("signed XPI contains an oversized member")
            total += member.file_size
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("signed XPI expands beyond the archive limit")

        manifest_bytes = archive.read("manifest.json")
        manifest = json.loads(manifest_bytes)
        extension_id = manifest.get("browser_specific_settings", {}).get("gecko", {}).get("id")
        if extension_id != EXPECTED_ID:
            raise ValueError("signed XPI has the wrong Firefox add-on ID")
        if set(manifest.get("permissions", [])) != EXPECTED_PERMISSIONS:
            raise ValueError("signed XPI permissions differ from the reviewed source")
        reviewed_manifest = expected_files["manifest.json"]
        # The approved AMO package reformats the manifest with two-space indentation.
        formatted_manifest = json.dumps(json.loads(reviewed_manifest), indent=2).encode("utf-8")
        if manifest_bytes not in (reviewed_manifest, formatted_manifest):
            raise ValueError("signed XPI manifest.json differs from the reviewed source")
        if archive.read("background.js") != expected_files["background.js"]:
            raise ValueError("signed XPI background.js differs from the reviewed source")
        if "META-INF/mozilla.rsa" not in names or "META-INF/manifest.mf" not in names:
            raise ValueError("XPI is not a Mozilla-signed artifact")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("xpi")
    parser.add_argument("--source-dir", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        verify(args.xpi, args.source_dir, args.sha256)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        print(f"Farside tabs XPI validation failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
