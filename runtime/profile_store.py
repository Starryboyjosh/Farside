"""Fail-closed validation for the host-provisioned Farside profile filesystem."""

from __future__ import annotations

import ctypes
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any


MARKER_NAME = ".farside-profile-store.json"
MARKER_FORMAT = "stargate-farside-profile-store-v1"
EXT4_MAGIC = 0xEF53


class ProfileStoreError(RuntimeError):
    pass


class _StatFs(ctypes.Structure):
    """Linux/glibc statfs layout on the supported 64-bit ARM and x86 hosts."""

    _fields_ = [
        ("f_type", ctypes.c_long),
        ("f_bsize", ctypes.c_long),
        ("f_blocks", ctypes.c_ulong),
        ("f_bfree", ctypes.c_ulong),
        ("f_bavail", ctypes.c_ulong),
        ("f_files", ctypes.c_ulong),
        ("f_ffree", ctypes.c_ulong),
        ("f_fsid", ctypes.c_int * 2),
        ("f_namelen", ctypes.c_long),
        ("f_frsize", ctypes.c_long),
        ("f_flags", ctypes.c_long),
        ("f_spare", ctypes.c_long * 4),
    ]


def filesystem_capacity(path: Path) -> tuple[int, int]:
    info = _StatFs()
    statfs = ctypes.CDLL(None, use_errno=True).statfs
    statfs.argtypes = (ctypes.c_char_p, ctypes.POINTER(_StatFs))
    statfs.restype = ctypes.c_int
    if statfs(os.fsencode(path), ctypes.byref(info)) != 0:
        error = ctypes.get_errno()
        raise ProfileStoreError(f"cannot inspect profile filesystem: {os.strerror(error)}")
    block_size = info.f_frsize or info.f_bsize
    return int(info.f_type) & 0xFFFFFFFF, int(info.f_blocks) * int(block_size)


def write_profile_store_marker(path: Path, quota_bytes: int) -> None:
    if quota_bytes < 64 * 1024 * 1024:
        raise ProfileStoreError("profile filesystem must reserve at least 64 MiB")
    marker = path / MARKER_NAME
    if marker.exists() or marker.is_symlink():
        raise ProfileStoreError("profile store marker already exists")
    marker.write_text(json.dumps({"format": MARKER_FORMAT, "quotaBytes": quota_bytes}) + "\n", encoding="utf-8")
    os.chown(marker, 0, 0)
    os.chmod(marker, 0o444)


def verify_profile_store(path: str | Path) -> dict[str, Any]:
    root = Path(path)
    if root.is_symlink() or not root.is_dir() or not os.path.ismount(root):
        raise ProfileStoreError("profile store is not a dedicated mounted filesystem")

    marker = root / MARKER_NAME
    try:
        marker_stat = marker.lstat()
        if not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_uid != 0 or marker_stat.st_mode & 0o022:
            raise ProfileStoreError("profile store marker is not protected by root ownership")
        data = json.loads(marker.read_text(encoding="utf-8"))
    except ProfileStoreError:
        raise
    except (OSError, ValueError) as exc:
        raise ProfileStoreError("profile store quota marker is missing or invalid") from exc

    if not isinstance(data, dict) or data.get("format") != MARKER_FORMAT:
        raise ProfileStoreError("profile store quota marker has an unsupported format")
    quota_bytes = data.get("quotaBytes")
    if isinstance(quota_bytes, bool) or not isinstance(quota_bytes, int) or quota_bytes < 64 * 1024 * 1024:
        raise ProfileStoreError("profile store quota marker has an invalid capacity")

    fs_type, capacity = filesystem_capacity(root)
    mount_flags = os.statvfs(root).f_flag
    if fs_type != EXT4_MAGIC:
        raise ProfileStoreError("profile store must use the bounded ext4 filesystem prepared by the host")
    if not mount_flags & os.ST_NODEV or not mount_flags & os.ST_NOSUID:
        raise ProfileStoreError("profile store must be mounted nodev and nosuid")
    if capacity <= 0 or capacity > quota_bytes:
        raise ProfileStoreError("profile filesystem capacity exceeds its declared hard limit")
    return {"quotaBytes": quota_bytes, "filesystemBytes": capacity}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "initialize":
        mount_path = Path(sys.argv[2])
        try:
            quota_bytes = int(sys.argv[3])
        except ValueError as exc:
            raise SystemExit("quota bytes must be an integer") from exc
        if not os.path.ismount(mount_path):
            raise SystemExit("refusing to initialize an unmounted profile store")
        fs_type, capacity = filesystem_capacity(mount_path)
        if fs_type != EXT4_MAGIC or capacity <= 0 or capacity > quota_bytes:
            raise SystemExit("mounted filesystem does not match the declared ext4 limit")
        write_profile_store_marker(mount_path, quota_bytes)
        print(json.dumps(verify_profile_store(mount_path), sort_keys=True))
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        print(json.dumps(verify_profile_store(sys.argv[2]), sort_keys=True))
    else:
        raise SystemExit("usage: profile_store.py initialize MOUNT_PATH QUOTA_BYTES | verify MOUNT_PATH")
