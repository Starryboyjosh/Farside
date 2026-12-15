import json
import hashlib
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import package_extension
import verify_signed_xpi


class SignedXpiTests(unittest.TestCase):
    def source(self, directory: Path, *, extension_id: str = verify_signed_xpi.EXPECTED_ID) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        manifest = {
            "permissions": ["tabs", "history", "bookmarks", "nativeMessaging"],
            "browser_specific_settings": {"gecko": {"id": extension_id}},
        }
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (directory / "background.js").write_text("// reviewed source", encoding="utf-8")
        return directory

    def build(self, path: Path, source: Path, *, signed: bool = True) -> None:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", (source / "manifest.json").read_bytes())
            archive.writestr("background.js", (source / "background.js").read_bytes())
            if signed:
                archive.writestr("META-INF/manifest.mf", "Manifest-Version: 1.0\n")
                archive.writestr("META-INF/mozilla.rsa", b"test signature envelope")

    def verify(self, path: Path, source: Path) -> None:
        verify_signed_xpi.verify(str(path), str(source), hashlib.sha256(path.read_bytes()).hexdigest())

    def test_accepts_expected_signed_xpi(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tabs.xpi"
            source = self.source(Path(directory) / "source")
            self.build(path, source)
            self.verify(path, source)

    def test_accepts_amo_manifest_formatting_but_rejects_manifest_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "tabs.xpi"
            source = self.source(root / "source")
            signed_source = self.source(root / "signed")
            manifest_path = signed_source / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            self.build(path, signed_source)
            self.verify(path, source)

            manifest["host_permissions"] = ["<all_urls>"]
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            self.build(path, signed_source)
            with self.assertRaisesRegex(ValueError, "manifest.json differs from the reviewed source"):
                self.verify(path, source)

    def test_rejects_unsigned_or_wrong_id_xpi(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tabs.xpi"
            source = self.source(Path(directory) / "source")
            self.build(path, source, signed=False)
            with self.assertRaisesRegex(ValueError, "Mozilla-signed"):
                self.verify(path, source)
            wrong_source = self.source(Path(directory) / "wrong", extension_id="other@example.org")
            self.build(path, wrong_source)
            with self.assertRaisesRegex(ValueError, "wrong Firefox add-on ID"):
                self.verify(path, source)

    def test_rejects_changed_source_even_when_id_and_signature_files_match(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tabs.xpi"
            source = self.source(Path(directory) / "source")
            self.build(path, source)
            (source / "background.js").write_text("// different", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from the reviewed source"):
                self.verify(path, source)

    def test_rejects_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tabs.xpi"
            source = self.source(Path(directory) / "source")
            self.build(path, source)
            with self.assertRaisesRegex(ValueError, "checksum does not match"):
                verify_signed_xpi.verify(str(path), str(source), "0" * 64)

    def test_signing_package_contains_only_runtime_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "source"
            result = package_extension.package(output)
            self.assertEqual(result, output)
            self.assertEqual({item.name for item in output.iterdir()}, {"manifest.json", "background.js"})
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(item.stat().st_mode) == 0o600 for item in output.iterdir()))

    def test_signing_package_rejects_reused_or_symlinked_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "source"
            package_extension.package(output)
            with self.assertRaisesRegex(ValueError, "fresh"):
                package_extension.package(output)

            link = root / "source-link"
            link.symlink_to(output, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "fresh"):
                package_extension.package(link)

    def test_signing_package_rejects_symlinked_or_nonregular_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source-files"
            source.mkdir()
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "version": package_extension.EXPECTED_VERSION,
                        "permissions": ["tabs", "history", "bookmarks", "nativeMessaging"],
                        "browser_specific_settings": {
                            "gecko": {
                                "id": package_extension.EXPECTED_ID,
                                "strict_min_version": "140.0",
                                "data_collection_permissions": package_extension.EXPECTED_DATA_COLLECTION,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            target = root / "background-target.js"
            target.write_text("// reviewed source", encoding="utf-8")
            (source / "background.js").symlink_to(target)
            with patch.object(package_extension, "HERE", source):
                with self.assertRaisesRegex(ValueError, "regular file"):
                    package_extension.package(root / "output")

            (source / "background.js").unlink()
            (source / "background.js").mkdir()
            with patch.object(package_extension, "HERE", source):
                with self.assertRaisesRegex(ValueError, "regular file"):
                    package_extension.package(root / "output-directory-source")

    def test_package_unique_uses_fresh_owner_only_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            first = package_extension.package_unique(parent)
            second = package_extension.package_unique(parent)
            self.assertNotEqual(first, second)
            self.assertEqual(stat.S_IMODE(first.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(second.stat().st_mode), 0o700)
            self.assertEqual(os.geteuid(), first.stat().st_uid)
            with self.assertRaisesRegex(ValueError, "not a symlink"):
                linked_parent = parent / "linked-parent"
                linked_parent.symlink_to(parent, target_is_directory=True)
                package_extension.package_unique(linked_parent)

    def test_manifest_declares_firefox_140_data_collection_consent(self):
        manifest = json.loads(
            (package_extension.HERE / "manifest.json").read_text(encoding="utf-8")
        )
        gecko = manifest["browser_specific_settings"]["gecko"]
        self.assertEqual(manifest["version"], package_extension.EXPECTED_VERSION)
        self.assertEqual(gecko["strict_min_version"], "140.0")
        self.assertEqual(
            gecko["data_collection_permissions"],
            {"required": ["bookmarksInfo", "browsingActivity"]},
        )


if __name__ == "__main__":
    unittest.main()
