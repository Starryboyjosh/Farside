"""Regression tests for privileged helper cleanup in the profile smoke runner."""

from __future__ import annotations

import json
import shutil
import sys
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import runtime_profile_smoke as profile_smoke  # noqa: E402


PROJECT = "farside-profile-e2e-test"


def compose_config() -> dict:
    return {
        "name": PROJECT,
        "services": {
            "web": {
                "image": f"{PROJECT}-web:local",
                "ports": [{"published": "13001", "host_ip": "127.0.0.1"}],
            },
            "egress": {"image": f"{PROJECT}-egress:local"},
            "browser": {
                "image": f"{PROJECT}-browser:local",
                "network_mode": "service:egress",
                "environment": {"FARSIDE_TABS_REQUIRED": "0"},
                "volumes": [{"type": "bind", "source": "/tmp/profile-store", "target": "/farside-data"}],
            },
            "broker": {"image": f"{PROJECT}-broker:local"},
        },
        "networks": {
            "browser_net": {
                "name": f"{PROJECT}-network",
                "ipam": {"config": [{"subnet": "172.29.240.0/24"}]},
            },
        },
    }


class ProfileSmokeHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        profile_smoke.HELPER_CLEANUP_FAILED = False

    def test_audit_accepts_the_image_built_by_profile_compose_override(self) -> None:
        with patch.object(profile_smoke, "compose", return_value=json.dumps(compose_config())):
            profile_smoke.audit_compose(
                PROJECT, Path("/tmp/runtime.env"), {}, Path("/tmp/profile-store"),
                13001, "172.29.240.0/24",
            )

    def test_audit_rejects_a_browser_image_tag_that_was_not_built(self) -> None:
        config = compose_config()
        config["services"]["browser"]["image"] = f"{PROJECT}-firefox:local"
        with patch.object(profile_smoke, "compose", return_value=json.dumps(config)):
            with self.assertRaisesRegex(RuntimeError, "uniquely tagged test images"):
                profile_smoke.audit_compose(
                    PROJECT, Path("/tmp/runtime.env"), {}, Path("/tmp/profile-store"),
                    13001, "172.29.240.0/24",
                )

    @unittest.skipUnless(shutil.which("docker"), "Docker CLI is unavailable")
    def test_actual_profile_compose_override_renders_consistent_image_names(self) -> None:
        version = profile_smoke.subprocess.run(
            ["docker", "compose", "version"], capture_output=True, text=True, check=False, timeout=10,
        )
        if version.returncode != 0:
            self.skipTest("Docker Compose plugin is unavailable")
        project = f"farside-profile-config-test-{profile_smoke.secrets.token_hex(3)}"
        with TemporaryDirectory(prefix="farside-profile-compose-test-") as temp:
            root = Path(temp)
            env_path, _ = profile_smoke.prepare_files(
                root, project, "172.29.240.0/24", 13001, root / "profiles",
            )
            env = profile_smoke.clean_environment()
            rendered = profile_smoke.compose(
                project, env_path, env, "config", "--format", "json", capture=True, timeout=30,
            )
            services = json.loads(rendered)["services"]
            self.assertEqual(services["browser"]["image"], f"{project}-browser:local")
            profile_smoke.audit_compose(
                project, env_path, env, root / "profiles", 13001, "172.29.240.0/24",
            )
            artifact = (root / "owner-tabs.xpi", "b" * 64)
            signed_env_path, _ = profile_smoke.prepare_files(
                root, project, "172.29.240.0/24", 13001, root / "profiles", artifact,
            )
            profile_smoke.audit_compose(
                project, signed_env_path, env, root / "profiles", 13001, "172.29.240.0/24", artifact,
            )
            with self.assertRaisesRegex(RuntimeError, "pinned read-only XPI mount"):
                profile_smoke.audit_compose(
                    project, signed_env_path, env, root / "profiles", 13001, "172.29.240.0/24",
                    (artifact[0], "c" * 64),
                )
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                profile_smoke.audit_compose(
                    project, signed_env_path, env, root / "profiles", 13001, "172.29.240.0/24",
                )

    def test_invalid_signed_artifact_exits_before_touching_docker(self) -> None:
        with TemporaryDirectory() as temp:
            xpi = Path(temp) / "invalid.xpi"
            xpi.write_bytes(b"not an XPI")
            with patch.object(profile_smoke, "snapshot_existing_farside") as inspect_docker:
                with self.assertRaises(profile_smoke.subprocess.CalledProcessError):
                    profile_smoke.main((xpi, "0" * 64))
            inspect_docker.assert_not_called()

    def test_timed_out_helper_wait_is_force_removed_and_absence_verified(self) -> None:
        with patch.object(
            profile_smoke,
            "run",
            side_effect=[None, TimeoutExpired(["docker", "wait", "helper"], 90)],
        ) as run, patch.object(
            profile_smoke.subprocess,
            "run",
            side_effect=[
                CompletedProcess([], 0, "helper\n", ""),
                CompletedProcess([], 1, "", "Error: No such object: helper\n"),
            ],
        ) as docker_run:
            with self.assertRaises(TimeoutExpired):
                profile_smoke.run_named_helper(PROJECT, "helper", ["--privileged"], env={}, timeout=90)

        self.assertEqual(run.call_count, 2)
        self.assertEqual(docker_run.call_count, 2)
        self.assertIn("docker", docker_run.call_args_list[0].args[0])
        self.assertIn("rm", docker_run.call_args_list[0].args[0])
        self.assertFalse(profile_smoke.HELPER_CLEANUP_FAILED)

    def test_unverified_helper_cleanup_remains_a_hard_failure(self) -> None:
        with patch.object(
            profile_smoke,
            "run",
            side_effect=[None, TimeoutExpired(["docker", "wait", "helper"], 90)],
        ), patch.object(
            profile_smoke.subprocess,
            "run",
            side_effect=[
                CompletedProcess([], 0, "helper\n", ""),
                CompletedProcess([], 0, '[{"Id":"helper"}]', ""),
            ],
        ):
            with self.assertRaisesRegex(RuntimeError, "still exists after forced removal"):
                profile_smoke.run_named_helper(PROJECT, "helper", ["--privileged"], env={}, timeout=90)

        self.assertTrue(profile_smoke.HELPER_CLEANUP_FAILED)

    def test_unresolved_helper_cleanup_prevents_profile_store_deletion(self) -> None:
        with TemporaryDirectory(prefix="farside-profile-main-test-") as temp:
            root = Path(temp) / "run"
            root.mkdir(mode=0o700)
            port = profile_smoke.reserve_loopback_port()
            with (
                patch.object(profile_smoke, "snapshot_existing_farside", return_value={}),
                patch.object(profile_smoke.tempfile, "mkdtemp", return_value=str(root)),
                patch.object(profile_smoke.shutil, "disk_usage", return_value=type("Usage", (), {"free": 10**12})()),
                patch.object(profile_smoke, "available_memory_bytes", return_value=10**12),
                patch.object(profile_smoke, "choose_subnet", return_value=profile_smoke.ipaddress.ip_network("172.29.240.0/24")),
                patch.object(profile_smoke, "reserve_loopback_port", return_value=port),
                patch.object(profile_smoke, "run", side_effect=["", "verified"]),
                patch.object(profile_smoke, "compose", return_value=""),
                patch.object(profile_smoke.subprocess, "run", return_value=CompletedProcess([], 1, "", "not found")),
                patch.object(profile_smoke, "set_users_file_owner"),
                patch.object(profile_smoke, "create_profile_store"),
                patch.object(profile_smoke, "is_ext4_mount", return_value=True),
                patch.object(profile_smoke, "audit_compose"),
                patch.object(profile_smoke, "wait_for_web"),
                patch.object(profile_smoke, "run_acceptance", side_effect=RuntimeError("synthetic acceptance failure")),
                patch.object(profile_smoke, "terminate_acceptance_process_group"),
                patch.object(profile_smoke, "cleanup_project_helpers", side_effect=RuntimeError("helper remains")),
                patch.object(profile_smoke, "remove_profile_store") as remove_store,
                patch.object(profile_smoke, "assert_no_labeled_resources"),
            ):
                with self.assertRaisesRegex(RuntimeError, "synthetic acceptance failure"):
                    profile_smoke.main()

        remove_store.assert_not_called()


if __name__ == "__main__":
    unittest.main()
