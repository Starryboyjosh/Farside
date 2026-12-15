"""Unit tests for the Farside egress namespace recovery monitor."""

from __future__ import annotations

import tempfile
import unittest
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

from egress_watchdog import EgressRecoveryWatchdog, WatchdogError, main


PROJECT = "farside-test"
EGRESS_ID = "a" * 64
BROWSER_ID = "b" * 64


def record(container_id: str, service: str, *, status: str = "running", health: str = "healthy",
           network_mode: str | None = None, error: str = "") -> dict:
    return {
        "Id": container_id,
        "Config": {"Labels": {
            "com.docker.compose.project": PROJECT,
            "com.docker.compose.service": service,
        }},
        "State": {"Status": status, "Health": {"Status": health}, "Error": error},
        "HostConfig": {"NetworkMode": network_mode or "bridge"},
    }


class FakeWatchdog(EgressRecoveryWatchdog):
    def __init__(self, *, egress_state: dict | None = None, browser_state: dict | None = None,
                 egress_namespace: str = "net-1", browser_namespace: str = "net-1") -> None:
        self.project = PROJECT
        self.egress = (EGRESS_ID, egress_state or record(EGRESS_ID, "egress"))
        self.browser = (BROWSER_ID, browser_state or record(BROWSER_ID, "browser"))
        self.namespaces = {EGRESS_ID: egress_namespace, BROWSER_ID: browser_namespace}
        self.compose_calls: list[tuple[str, ...]] = []

    def _service_container(self, service: str):
        return self.egress if service == "egress" else self.browser

    def _namespace_inode(self, container_id: str) -> str:
        return self.namespaces[container_id]

    def _compose(self, *args: str, timeout: int = 60) -> str:
        self.compose_calls.append(args)
        self.browser = ("c" * 64, record("c" * 64, "browser"))
        self.namespaces["c" * 64] = self.namespaces[EGRESS_ID]
        return ""


class EgressRecoveryWatchdogTests(unittest.TestCase):
    def make_docker_watchdog(self, responses: list[CompletedProcess[str]]) -> EgressRecoveryWatchdog:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env_file = Path(temp.name) / "runtime.env"
        compose_file = Path(temp.name) / "compose.yaml"
        env_file.write_text("", encoding="utf-8")
        compose_file.write_text("services: {}\n", encoding="utf-8")
        return EgressRecoveryWatchdog(
            project=PROJECT,
            env_file=env_file,
            compose_files=[compose_file],
            runner=lambda *args, **kwargs: responses.pop(0),
        )

    def test_service_discovery_confirms_compose_labels_after_docker_filter(self) -> None:
        container_id = "a" * 64
        responses = [
            CompletedProcess([], 0, f"{container_id}\n", ""),
            CompletedProcess([], 0, json.dumps([record(container_id, "egress")]), ""),
        ]
        watchdog = self.make_docker_watchdog(responses)
        discovered = watchdog._service_container("egress")
        self.assertEqual(discovered[0], container_id)

    def test_service_discovery_rejects_wrong_project_even_when_docker_filter_matches(self) -> None:
        container_id = "a" * 64
        wrong_project = record(container_id, "egress")
        wrong_project["Config"]["Labels"]["com.docker.compose.project"] = "other-project"
        responses = [
            CompletedProcess([], 0, f"{container_id}\n", ""),
            CompletedProcess([], 0, json.dumps([wrong_project]), ""),
        ]
        watchdog = self.make_docker_watchdog(responses)
        with self.assertRaisesRegex(WatchdogError, "labels do not match"):
            watchdog._service_container("egress")

    def test_service_discovery_rejects_multiple_matching_containers(self) -> None:
        responses = [CompletedProcess([], 0, f"{'a' * 64}\n{'b' * 64}\n", "")]
        watchdog = self.make_docker_watchdog(responses)
        with self.assertRaisesRegex(WatchdogError, "expected one egress"):
            watchdog._service_container("egress")

    def test_matching_namespaces_are_left_alone(self) -> None:
        watchdog = FakeWatchdog()
        self.assertFalse(watchdog.reconcile_once())
        self.assertEqual(watchdog.compose_calls, [])

    def test_unhealthy_egress_is_not_followed_by_browser_recreation(self) -> None:
        watchdog = FakeWatchdog(egress_state=record(EGRESS_ID, "egress", health="starting"),
                                egress_namespace="net-2", browser_namespace="net-1")
        self.assertFalse(watchdog.reconcile_once())
        self.assertEqual(watchdog.compose_calls, [])

    def test_stale_stopped_browser_network_donor_is_replaced(self) -> None:
        watchdog = FakeWatchdog(
            browser_state=record(BROWSER_ID, "browser", status="created", network_mode=f"container:{'c' * 64}"),
        )
        self.assertTrue(watchdog.reconcile_once(wait_seconds=0.1))
        self.assertEqual(watchdog.compose_calls,
                         [("up", "--detach", "--no-deps", "--force-recreate", "browser")])

    def test_intentionally_stopped_browser_on_current_donor_is_left_alone(self) -> None:
        watchdog = FakeWatchdog(
            browser_state=record(BROWSER_ID, "browser", status="exited", network_mode=f"container:{EGRESS_ID}"),
        )
        self.assertFalse(watchdog.reconcile_once())
        self.assertEqual(watchdog.compose_calls, [])

    def test_intentionally_stopped_browser_with_stale_donor_is_not_revived(self) -> None:
        watchdog = FakeWatchdog(
            browser_state=record(BROWSER_ID, "browser", status="exited", network_mode=f"container:{'c' * 64}"),
        )
        self.assertFalse(watchdog.reconcile_once())
        self.assertEqual(watchdog.compose_calls, [])

    def test_exited_browser_with_docker_start_error_and_stale_donor_is_recovered(self) -> None:
        watchdog = FakeWatchdog(
            browser_state=record(BROWSER_ID, "browser", status="exited", error="network namespace donor is missing",
                                 network_mode=f"container:{'c' * 64}"),
        )
        self.assertTrue(watchdog.reconcile_once(wait_seconds=0.1))
        self.assertEqual(len(watchdog.compose_calls), 1)

    def test_diverged_namespace_recreates_only_browser_and_waits_for_reattachment(self) -> None:
        watchdog = FakeWatchdog(egress_namespace="net-2", browser_namespace="net-1")
        self.assertTrue(watchdog.reconcile_once(wait_seconds=0.1))
        self.assertEqual(
            watchdog.compose_calls,
            [("up", "--detach", "--no-deps", "--force-recreate", "browser")],
        )
        self.assertEqual(watchdog.browser[0], "c" * 64)

    def test_duplicate_service_containers_fail_closed(self) -> None:
        class DuplicateWatchdog(FakeWatchdog):
            def _service_container(self, service: str):
                if service == "egress":
                    raise WatchdogError("expected one egress container")
                return super()._service_container(service)

        with self.assertRaises(WatchdogError):
            DuplicateWatchdog().reconcile_once()

    def test_project_and_docker_socket_validation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            env_file = Path(temp) / "runtime.env"
            compose_file = Path(temp) / "compose.yaml"
            env_file.write_text("", encoding="utf-8")
            compose_file.write_text("services: {}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                EgressRecoveryWatchdog(project="Farside", env_file=env_file, compose_files=[compose_file])
            with self.assertRaises(ValueError):
                EgressRecoveryWatchdog(
                    project=PROJECT,
                    env_file=env_file,
                    compose_files=[compose_file],
                    docker_host="tcp://127.0.0.1:2375",
                )

    def test_once_mode_reports_docker_command_timeout_as_recovery_failure(self) -> None:
        class TimedOutWatchdog:
            def __init__(self, **_kwargs) -> None:
                pass

            def reconcile_once(self) -> bool:
                raise TimeoutExpired(["docker", "inspect"], 10)

        with tempfile.TemporaryDirectory() as temp:
            env_file = Path(temp) / "runtime.env"
            env_file.write_text("", encoding="utf-8")
            with patch("egress_watchdog.EgressRecoveryWatchdog", TimedOutWatchdog):
                self.assertEqual(main(["--project", PROJECT, "--env-file", str(env_file), "--once"]), 1)


if __name__ == "__main__":
    unittest.main()
