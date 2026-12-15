"""Daemon-free contract tests for the isolated Raspberry Pi test Compose overlay."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASE_COMPOSE = ROOT / "runtime" / "compose.yaml"
TEST_COMPOSE = ROOT / "runtime" / "compose.test-images.yaml"
TEST_ENV_EXAMPLE = ROOT / "runtime" / ".env.pi-test.example"


class PiTestComposeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        docker = shutil.which("docker")
        if docker is None:
            raise unittest.SkipTest("Docker Compose CLI is required for daemon-free config checks")
        version = subprocess.run(
            [docker, "compose", "version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if version.returncode != 0:
            raise unittest.SkipTest("Docker Compose CLI is unavailable")
        cls.docker = docker

    def _render(
        self,
        env_file: Path,
        *,
        project: str,
        overlay: bool,
        process_env: dict[str, str] | None = None,
    ) -> dict[str, object]:
        command = [
            self.docker,
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "--file",
            str(BASE_COMPOSE),
        ]
        if overlay:
            command.extend(("--file", str(TEST_COMPOSE)))
        command.extend(("config", "--format", "json"))
        result = subprocess.run(
            command,
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            env={
                **{key: value for key, value in os.environ.items()
                   if not key.startswith("FARSIDE_") and key != "COMPOSE_PROJECT_NAME"},
                **(process_env or {}),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _env_file(
        self,
        path: Path,
        *,
        project: str,
        image_tag: str,
        profile: Path,
        port: int,
        subnet: str = "172.31.240.0/24",
    ) -> None:
        users = path.parent / "users.json"
        xpi = path.parent / "tabs.xpi"
        users.write_text('{"users":[]}', encoding="utf-8")
        xpi.write_bytes(b"render-only placeholder; never a signed XPI")
        values = {
            "FARSIDE_PROJECT_NAME": project,
            "FARSIDE_IMAGE_TAG": image_tag,
            "FARSIDE_PORT": str(port),
            "FARSIDE_PUBLIC_ORIGIN": "https://farside.invalid",
            "FARSIDE_COOKIE_SECURE": "true",
            "FARSIDE_STREAM_MASTER_TOKEN": "synthetic-render-only-token",
            "FARSIDE_USERS_FILE": str(users),
            "FARSIDE_BROKER_UID": "10001",
            "FARSIDE_PROFILE_STORE_DIR": str(profile),
            "FARSIDE_TABS_SIGNED_XPI": str(xpi),
            "FARSIDE_TABS_SIGNED_XPI_SHA256": "0" * 64,
            "FARSIDE_SUBNET": subnet,
            "FARSIDE_WEB_IP": f"{subnet.rsplit('.', 1)[0]}.3",
            "FARSIDE_EGRESS_IP": f"{subnet.rsplit('.', 1)[0]}.2",
            "FARSIDE_BROKER_IP": f"{subnet.rsplit('.', 1)[0]}.4",
            "FARSIDE_TRUSTED_PROXY_IP": f"{subnet.rsplit('.', 1)[0]}.3",
        }
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
        path.chmod(0o600)

    def test_pi_test_overlay_uses_only_separate_test_resources(self) -> None:
        with tempfile.TemporaryDirectory(prefix="farside-pi-compose-contract-") as temp:
            root = Path(temp)
            production_profile = root / "production-profile"
            test_profile = root / "test-profile"
            production_profile.mkdir(mode=0o700)
            test_profile.mkdir(mode=0o700)
            production_env = root / "production.env"
            test_env = root / "runtime-pi-test.env"
            self._env_file(production_env, project="farside-runtime", image_tag="unused", profile=production_profile, port=13000, subnet="172.30.0.0/24")
            self._env_file(test_env, project="farside-pi-test", image_tag="contract-unique", profile=test_profile, port=13001)

            production = self._render(production_env, project="farside-runtime", overlay=False)
            test = self._render(test_env, project="farside-pi-test", overlay=True)

            production_services = production["services"]
            test_services = test["services"]
            self.assertEqual(production["name"], "farside-runtime")
            self.assertEqual(test["name"], "farside-pi-test")
            self.assertEqual(production_services["web"]["image"], "farside/web:local")
            for service, image in {
                "web": "farside/web:pi-test-contract-unique",
                "egress": "farside/egress:pi-test-contract-unique",
                "browser": "farside/firefox:pi-test-contract-unique",
                "broker": "farside/broker:pi-test-contract-unique",
            }.items():
                self.assertEqual(test_services[service]["image"], image)

            self.assertEqual(production_services["web"]["ports"][0]["published"], "13000")
            self.assertEqual(test_services["web"]["ports"], [{
                "mode": "ingress",
                "host_ip": "127.0.0.1",
                "target": 8080,
                "published": "13001",
                "protocol": "tcp",
            }])
            self.assertNotIn("ports", test_services["browser"])
            self.assertEqual(test_services["browser"]["environment"]["FARSIDE_TABS_REQUIRED"], "1")

            production_network = production["networks"]["browser_net"]
            test_network = test["networks"]["browser_net"]
            self.assertEqual(production_network["name"], "farside-browser-net")
            self.assertEqual(test_network["name"], "farside-pi-test-contract-unique-network")
            self.assertEqual(production_network["ipam"]["config"], [{"subnet": "172.30.0.0/24"}])
            self.assertEqual(test_network["ipam"]["config"], [{"subnet": "172.31.240.0/24"}])

            production_volumes = {item["name"] for item in production["volumes"].values()}
            test_volumes = {item["name"] for item in test["volumes"].values()}
            self.assertEqual(production_volumes, {
                "farside-runtime-firefox-config",
                "farside-runtime-ipc",
                "farside-runtime-broker-data",
            })
            self.assertEqual(test_volumes, {
                "farside-pi-test-contract-unique-firefox-config",
                "farside-pi-test-contract-unique-ipc",
                "farside-pi-test-contract-unique-broker-data",
            })
            self.assertTrue(production_volumes.isdisjoint(test_volumes))
            production_profile_mount = next(v for v in production_services["browser"]["volumes"] if v["target"] == "/farside-data")
            test_profile_mount = next(v for v in test_services["browser"]["volumes"] if v["target"] == "/farside-data")
            self.assertEqual(production_profile_mount["source"], str(production_profile))
            self.assertEqual(test_profile_mount["source"], "/srv/farside/profiles-pi-test")

    def test_test_overlay_rejects_incomplete_secret_and_tag_template(self) -> None:
        result = subprocess.run(
            [
                self.docker,
                "compose",
                "--project-name",
                "farside-pi-test",
                "--env-file",
                str(TEST_ENV_EXAMPLE),
                "--file",
                str(BASE_COMPOSE),
                "--file",
                str(TEST_COMPOSE),
                "config",
                "--quiet",
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            env={key: value for key, value in os.environ.items()
                 if not key.startswith("FARSIDE_") and key != "COMPOSE_PROJECT_NAME"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue("FARSIDE_STREAM_MASTER_TOKEN" in result.stderr or "FARSIDE_TABS_SIGNED_XPI_SHA256" in result.stderr)

    def test_overlay_pins_profile_path_when_host_exports_production_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="farside-pi-compose-env-override-") as temp:
            root = Path(temp)
            test_profile = root / "test-profile"
            test_profile.mkdir(mode=0o700)
            env_file = root / "runtime-pi-test.env"
            self._env_file(env_file, project="farside-pi-test", image_tag="env-override", profile=test_profile, port=13001)

            rendered = self._render(
                env_file,
                project="farside-pi-test",
                overlay=True,
                process_env={
                    "FARSIDE_PROFILE_STORE_DIR": "/srv/farside/profiles",
                    "FARSIDE_TABS_REQUIRED": "0",
                },
            )
            browser = rendered["services"]["browser"]
            profile_mount = next(volume for volume in browser["volumes"] if volume["target"] == "/farside-data")
            self.assertEqual(profile_mount["source"], "/srv/farside/profiles-pi-test")
            self.assertEqual(browser["environment"]["FARSIDE_TABS_REQUIRED"], "1")

    def test_local_suffix_cannot_reuse_regular_image_tags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="farside-pi-compose-local-tag-") as temp:
            root = Path(temp)
            profile = root / "profile"
            profile.mkdir(mode=0o700)
            env_file = root / "runtime-pi-test.env"
            self._env_file(env_file, project="farside-pi-test", image_tag="local", profile=profile, port=13001)
            rendered = self._render(env_file, project="farside-pi-test", overlay=True)

            production_images = {
                "web": "farside/web:local",
                "egress": "farside/egress:local",
                "browser": "farside/firefox:local",
                "broker": "farside/broker:local",
            }
            for service, production_image in production_images.items():
                self.assertTrue(rendered["services"][service]["image"].endswith(":pi-test-local"))
                self.assertNotEqual(rendered["services"][service]["image"], production_image)

    def test_compose_images_resolves_test_broker_for_hash_prompt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="farside-pi-compose-broker-image-") as temp:
            root = Path(temp)
            profile = root / "profile"
            profile.mkdir(mode=0o700)
            env_file = root / "runtime-pi-test.env"
            self._env_file(env_file, project="farside-pi-test", image_tag="hash-prompt", profile=profile, port=13001)
            result = subprocess.run(
                [
                    self.docker,
                    "compose",
                    "--project-name",
                    "farside-pi-test",
                    "--env-file",
                    str(env_file),
                    "--file",
                    str(BASE_COMPOSE),
                    "--file",
                    str(TEST_COMPOSE),
                    "config",
                    "--images",
                    "broker",
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
                env={key: value for key, value in os.environ.items()
                     if not key.startswith("FARSIDE_") and key != "COMPOSE_PROJECT_NAME"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "farside/broker:pi-test-hash-prompt")


if __name__ == "__main__":
    unittest.main()
