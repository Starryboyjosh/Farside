from __future__ import annotations

import json
import unittest
from pathlib import Path


class FirefoxPolicyTests(unittest.TestCase):
    def test_unsolicited_popup_blocking_is_locked_without_preapproved_origins(self):
        runtime_dir = Path(__file__).parent
        policy_path = runtime_dir / "policies.json"
        policies = json.loads(policy_path.read_text(encoding="utf-8"))["policies"]

        self.assertIs(policies["PopupBlocking"]["Default"], True)
        self.assertTrue(policies["PopupBlocking"]["Locked"])
        self.assertNotIn("Allow", policies["PopupBlocking"])

        dockerfile = (runtime_dir / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn(
            "COPY runtime/policies.json /usr/lib/firefox/distribution/policies.json",
            dockerfile,
        )

    def test_production_tabs_extension_is_source_pinned_and_signature_enforced(self):
        runtime_dir = Path(__file__).parent
        dockerfile = (runtime_dir / "Dockerfile").read_text(encoding="utf-8")
        worker_init = (runtime_dir / "session-worker-init").read_text(encoding="utf-8")
        policies = json.loads((runtime_dir / "policies.json").read_text(encoding="utf-8"))["policies"]
        host_manifest = json.loads(
            (runtime_dir / "tabs-extension" / "native-messaging-host.json").read_text(encoding="utf-8")
        )

        self.assertIn("/usr/local/share/farside-tabs-source", dockerfile)
        self.assertIn("runtime/tabs-extension/host.py", dockerfile)
        self.assertIn('"${FARSIDE_TABS_REQUIRED:-0}" == "1"', worker_init)
        self.assertIn("verify-farside-tabs-xpi", worker_init)
        self.assertIn("FARSIDE_TABS_SIGNED_XPI_SHA256", worker_init)
        self.assertEqual(
            policies["ExtensionSettings"]["tabs@farside.local"],
            {
                "installation_mode": "force_installed",
                "install_url": "file:///usr/lib/firefox/distribution/extensions/farside-tabs.xpi",
            },
        )
        self.assertTrue(policies["DisableDeveloperTools"])
        self.assertEqual(host_manifest["allowed_extensions"], ["tabs@farside.local"])
        self.assertEqual(host_manifest["path"], "/usr/local/libexec/farside-tabs-host")
        self.assertNotIn("xpinstall.signatures.required", worker_init)


if __name__ == "__main__":
    unittest.main()
