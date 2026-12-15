"""Repair Firefox's shared network namespace after an egress container restart."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COMPOSE_FILE = ROOT / "runtime" / "compose.yaml"
DOCKER_HOST = "unix:///var/run/docker.sock"
NAMESPACE_PROBE = "import os; print(os.stat('/proc/self/ns/net').st_ino)"
PROJECT_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
CONTAINER_ID_PATTERN = re.compile(r"^[a-f0-9]{64}$")


class WatchdogError(RuntimeError):
    """Raised when runtime identity or recovery checks fail closed."""


class EgressRecoveryWatchdog:
    """Observe one Compose project and reattach only its browser service."""

    def __init__(
        self,
        *,
        project: str,
        env_file: Path,
        compose_files: list[Path] | None = None,
        docker_host: str = DOCKER_HOST,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        if not PROJECT_PATTERN.fullmatch(project):
            raise ValueError("Compose project must be a lowercase identifier")
        if not docker_host.startswith("unix://"):
            raise ValueError("watchdog requires a local Unix Docker socket")
        self.project = project
        self.env_file = env_file.resolve(strict=True)
        self.compose_files = [path.resolve(strict=True) for path in (compose_files or [DEFAULT_COMPOSE_FILE])]
        self.docker_host = docker_host
        self._runner = runner or subprocess.run

    def _run(self, args: list[str], *, timeout: int = 10, check: bool = True) -> str:
        result = self._runner(
            args,
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
            env={**os.environ, "DOCKER_HOST": self.docker_host},
        )
        if check and result.returncode != 0:
            diagnostic = (result.stderr or result.stdout or "Docker command failed").strip()
            raise WatchdogError(diagnostic[:400])
        return result.stdout.strip()

    def _docker(self, *args: str, timeout: int = 10, check: bool = True) -> str:
        return self._run(["docker", "--host", self.docker_host, *args], timeout=timeout, check=check)

    def _compose(self, *args: str, timeout: int = 60) -> str:
        command = ["docker", "--host", self.docker_host, "compose", "--project-name", self.project,
                   "--env-file", str(self.env_file)]
        for compose_file in self.compose_files:
            command.extend(("--file", str(compose_file)))
        command.extend(args)
        return self._run(command, timeout=timeout)

    def _service_container(self, service: str) -> tuple[str, dict[str, object]] | None:
        ids = self._docker(
            "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={self.project}",
            "--filter", f"label=com.docker.compose.service={service}",
        ).split()
        if not ids:
            return None
        if len(ids) != 1:
            raise WatchdogError(f"expected one {service} container in the configured Compose project")
        raw = self._docker("inspect", ids[0])
        records = json.loads(raw)
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            raise WatchdogError(f"Docker returned an invalid inspection for {service}")
        record = records[0]
        labels = record.get("Config", {}).get("Labels") or {}  # type: ignore[union-attr]
        if labels.get("com.docker.compose.project") != self.project or labels.get("com.docker.compose.service") != service:
            raise WatchdogError(f"{service} container labels do not match the selected project")
        container_id = str(record.get("Id") or "")
        if not CONTAINER_ID_PATTERN.fullmatch(container_id):
            raise WatchdogError(f"{service} container has an invalid identifier")
        return container_id, record

    def _namespace_inode(self, container_id: str) -> str:
        return self._docker("exec", container_id, "python3", "-c", NAMESPACE_PROBE, timeout=10)

    def _recreate_stale_browser_binding(self, *, wait_seconds: float) -> bool:
        self._compose("up", "--detach", "--no-deps", "--force-recreate", "browser", timeout=120)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            current_egress = self._service_container("egress")
            current_browser = self._service_container("browser")
            if current_egress is not None and current_browser is not None:
                current_egress_id, current_egress_record = current_egress
                current_browser_id, current_browser_record = current_browser
                current_health = (current_egress_record.get("State") or {}).get("Health") or {}
                current_status = (current_browser_record.get("State") or {}).get("Status")
                if current_health.get("Status") == "healthy" and current_status == "running":
                    try:
                        if self._namespace_inode(current_egress_id) == self._namespace_inode(current_browser_id):
                            return True
                    except WatchdogError:
                        pass
            time.sleep(1)
        raise WatchdogError("Firefox did not rejoin the egress network namespace after stale binding recovery")

    def reconcile_once(self, *, wait_seconds: float = 45.0) -> bool:
        """Recreate the browser if its network namespace diverged; return whether repaired."""
        egress = self._service_container("egress")
        browser = self._service_container("browser")
        if egress is None or browser is None:
            return False
        egress_id, egress_record = egress
        browser_id, browser_record = browser
        egress_state = egress_record.get("State") or {}
        browser_state = browser_record.get("State") or {}
        egress_health = egress_state.get("Health") or {}
        if egress_state.get("Status") != "running" or egress_health.get("Status") != "healthy":
            return False
        if browser_state.get("Status") != "running":
            network_mode = (browser_record.get("HostConfig") or {}).get("NetworkMode")
            prefix, separator, donor_id = str(network_mode or "").partition(":")
            stale_donor = (prefix == "container" and bool(separator)
                           and bool(CONTAINER_ID_PATTERN.fullmatch(donor_id)) and donor_id != egress_id)
            start_failed = browser_state.get("Status") in {"created", "restarting"} or bool(browser_state.get("Error"))
            if not stale_donor or not start_failed:
                return False
            print(
                f"Farside browser for project {self.project} references a replaced egress container; recreating browser service.",
                flush=True,
            )
            return self._recreate_stale_browser_binding(wait_seconds=wait_seconds)

        try:
            egress_namespace = self._namespace_inode(egress_id)
            browser_namespace = self._namespace_inode(browser_id)
        except WatchdogError:
            # The containers may be in a restart transition. Recheck next loop.
            return False
        if not egress_namespace or egress_namespace == browser_namespace:
            return False

        print(
            f"Farside egress namespace changed for project {self.project}; recreating browser service.",
            flush=True,
        )
        self._compose("up", "--detach", "--no-deps", "--force-recreate", "browser", timeout=120)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            current_egress = self._service_container("egress")
            current_browser = self._service_container("browser")
            if current_egress is not None and current_browser is not None:
                current_egress_id, current_egress_record = current_egress
                current_browser_id, current_browser_record = current_browser
                current_health = (current_egress_record.get("State") or {}).get("Health") or {}
                current_browser_state = current_browser_record.get("State") or {}
                if current_health.get("Status") == "healthy" and current_browser_state.get("Status") == "running":
                    try:
                        if self._namespace_inode(current_egress_id) == self._namespace_inode(current_browser_id):
                            print("Farside browser rejoined the current egress network namespace.", flush=True)
                            return True
                    except WatchdogError:
                        pass
            time.sleep(1)
        raise WatchdogError("Firefox did not rejoin the egress network namespace after recreation")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="exact Docker Compose project name")
    parser.add_argument("--env-file", required=True, type=Path, help="private Compose environment file")
    parser.add_argument("--compose-file", action="append", type=Path, dest="compose_files",
                        help="Compose file; repeat to include overrides (default: runtime/compose.yaml)")
    parser.add_argument("--docker-host", default=DOCKER_HOST, help="local Docker Unix socket URL")
    parser.add_argument("--interval", type=float, default=2.0, help="watch interval in seconds")
    parser.add_argument("--once", action="store_true", help="perform one reconciliation check and exit")
    args = parser.parse_args(argv)
    if args.interval < 0.5 or args.interval > 60:
        parser.error("--interval must be between 0.5 and 60 seconds")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        watchdog = EgressRecoveryWatchdog(
            project=args.project,
            env_file=args.env_file,
            compose_files=args.compose_files,
            docker_host=args.docker_host,
        )
    except (OSError, ValueError) as exc:
        print(f"Farside egress watchdog configuration error: {exc}", file=sys.stderr)
        return 2

    if args.once:
        try:
            watchdog.reconcile_once()
        except (WatchdogError, subprocess.TimeoutExpired) as exc:
            print(f"Farside egress watchdog recovery error: {exc}", file=sys.stderr)
            return 1
        return 0

    while True:
        try:
            watchdog.reconcile_once()
        except (WatchdogError, subprocess.TimeoutExpired) as exc:
            print(f"Farside egress watchdog will retry: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
