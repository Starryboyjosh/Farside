from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import profile_store
from profile_store import MARKER_FORMAT, MARKER_NAME, ProfileStoreError, verify_profile_store
from session_worker import SessionWorker, WorkerError


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.marker = self.root / MARKER_NAME
        self.marker.write_text(json.dumps({"format": MARKER_FORMAT, "quotaBytes": 256 * 1024 * 1024}), encoding="utf-8")
        self.marker.chmod(0o444)
        self.real_lstat = Path.lstat

    def tearDown(self):
        if self.marker.exists():
            self.marker.chmod(0o600)
        self.temp.cleanup()

    def verify_with(self, *, fs_type=profile_store.EXT4_MAGIC, capacity=128 * 1024 * 1024, flags=os.ST_NODEV | os.ST_NOSUID):
        def fake_lstat(path):
            if path == self.marker:
                return SimpleNamespace(st_mode=stat.S_IFREG | 0o444, st_uid=0)
            return self.real_lstat(path)

        with (
            patch("profile_store.os.path.ismount", return_value=True),
            patch("profile_store.Path.lstat", fake_lstat),
            patch("profile_store.filesystem_capacity", return_value=(fs_type, capacity)),
            patch("profile_store.os.statvfs", return_value=SimpleNamespace(f_flag=flags)),
        ):
            return verify_profile_store(self.root)

    def test_linux_statfs_reports_a_positive_filesystem_capacity(self):
        fs_type, capacity = profile_store.filesystem_capacity(Path("/home"))
        self.assertGreater(fs_type, 0)
        self.assertGreater(capacity, 0)

    def test_accepts_mounted_ext4_store_with_capacity_at_or_below_the_declared_limit(self):
        result = self.verify_with()
        self.assertEqual(result["quotaBytes"], 256 * 1024 * 1024)
        self.assertEqual(result["filesystemBytes"], 128 * 1024 * 1024)

    def test_rejects_missing_mount_or_marker(self):
        with patch("profile_store.os.path.ismount", return_value=False):
            with self.assertRaisesRegex(ProfileStoreError, "dedicated mounted filesystem"):
                verify_profile_store(self.root)
        self.marker.unlink()
        with patch("profile_store.os.path.ismount", return_value=True):
            with self.assertRaisesRegex(ProfileStoreError, "marker is missing"):
                verify_profile_store(self.root)

    def test_rejects_wrong_filesystem_unbounded_capacity_and_missing_mount_flags(self):
        with self.assertRaisesRegex(ProfileStoreError, "must use the bounded ext4"):
            self.verify_with(fs_type=0x9123683E)
        with self.assertRaisesRegex(ProfileStoreError, "exceeds its declared hard limit"):
            self.verify_with(capacity=300 * 1024 * 1024)
        with self.assertRaisesRegex(ProfileStoreError, "mounted nodev and nosuid"):
            self.verify_with(flags=0)

    def test_production_worker_refuses_to_create_profile_directories_without_quota(self):
        root = self.root / "worker-store"
        with patch("session_worker.verify_profile_store", side_effect=ProfileStoreError("not mounted")):
            with self.assertRaisesRegex(WorkerError, "storage quota is not available"):
                SessionWorker(str(self.root / "worker.sock"), str(root), require_profile_store_quota=True)
        self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
