#!/usr/bin/env python3
"""Create a clean, reproducible source directory for Mozilla signing."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED_ID = "tabs@farside.local"
EXPECTED_VERSION = "0.1.1"
EXPECTED_DATA_COLLECTION = {"required": ["bookmarksInfo", "browsingActivity"]}
PACKAGE_FILES = ("manifest.json", "background.js")
PACKAGE_DIRECTORY_MODE = 0o700
PACKAGE_FILE_MODE = 0o600


def _source_bytes(name: str) -> bytes:
    """Read one reviewed source file without following a symbolic link."""

    source = HERE / name
    try:
        metadata = source.lstat()
    except OSError as exc:
        raise ValueError(f"package source {name} is unavailable") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"package source {name} must be a regular file")
    try:
        source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise ValueError(f"package source {name} must be a regular file") from exc
    try:
        opened = os.fstat(source_fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError(f"package source {name} must be a regular file")
        with os.fdopen(source_fd, "rb") as source_file:
            source_fd = -1
            return source_file.read()
    finally:
        if source_fd != -1:
            os.close(source_fd)


def _validate_manifest(manifest: dict[str, object]) -> None:
    browser_settings = manifest.get("browser_specific_settings")
    if not isinstance(browser_settings, dict):
        raise ValueError("Firefox browser-specific settings are missing")
    gecko = browser_settings.get("gecko")
    if not isinstance(gecko, dict):
        raise ValueError("Firefox Gecko settings are missing")
    if gecko.get("id") != EXPECTED_ID:
        raise ValueError("extension ID differs from the native host allowlist")
    if manifest.get("version") != EXPECTED_VERSION:
        raise ValueError("extension version differs from the reviewed signed source")
    permissions = manifest.get("permissions")
    if not isinstance(permissions, list) or set(permissions) != {
        "tabs",
        "history",
        "bookmarks",
        "nativeMessaging",
    }:
        raise ValueError("extension permissions differ from the reviewed contract")
    if gecko.get("strict_min_version") != "140.0":
        raise ValueError("Firefox minimum must support built-in data collection consent")
    if gecko.get("data_collection_permissions") != EXPECTED_DATA_COLLECTION:
        raise ValueError("data collection permissions differ from the reviewed contract")


def _open_fresh_directory(output: Path) -> int:
    """Create *output* exactly once and return an owner-only directory fd."""

    output = Path(output)
    if os.path.lexists(output):
        raise ValueError("output directory must be fresh and must not already exist")
    try:
        output.mkdir(mode=PACKAGE_DIRECTORY_MODE)
    except FileExistsError as exc:
        raise ValueError("output directory must be fresh and must not already exist") from exc
    try:
        directory_fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        metadata = os.fstat(directory_fd)
        os.fchmod(directory_fd, PACKAGE_DIRECTORY_MODE)
        metadata = os.fstat(directory_fd)
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != PACKAGE_DIRECTORY_MODE
        ):
            raise ValueError("output directory must be owner-only and owned by the current user")
        return directory_fd
    except BaseException:
        try:
            os.close(directory_fd)
        except UnboundLocalError:
            pass
        raise


def _write_package_file(directory_fd: int, name: str, contents: bytes) -> None:
    file_fd = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        PACKAGE_FILE_MODE,
        dir_fd=directory_fd,
    )
    try:
        os.fchmod(file_fd, PACKAGE_FILE_MODE)
        with os.fdopen(file_fd, "wb") as destination:
            file_fd = -1
            destination.write(contents)
    finally:
        if file_fd != -1:
            os.close(file_fd)


def package(output: Path) -> Path:
    """Copy the reviewed source into a newly-created owner-only directory."""

    source_contents = {name: _source_bytes(name) for name in PACKAGE_FILES}
    try:
        manifest = json.loads(source_contents["manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("manifest.json is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain an object")
    _validate_manifest(manifest)

    directory_fd = _open_fresh_directory(Path(output))
    try:
        for name, contents in source_contents.items():
            _write_package_file(directory_fd, name, contents)
    finally:
        os.close(directory_fd)
    return Path(output)


def package_unique(parent: Path) -> Path:
    """Create a fresh package below *parent* and return its unique path."""

    parent = Path(parent)
    try:
        metadata = parent.lstat()
    except OSError as exc:
        raise ValueError("package parent must be an existing directory") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("package parent must be an existing directory, not a symlink")
    for _ in range(16):
        candidate = parent / f"farside-tabs-source-{secrets.token_hex(16)}"
        try:
            return package(candidate)
        except ValueError as exc:
            if "must be fresh" not in str(exc):
                raise
    raise ValueError("could not allocate a fresh package directory")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--parent", type=Path)
    args = parser.parse_args()
    output = package(args.output) if args.output is not None else package_unique(args.parent)
    print(output)
