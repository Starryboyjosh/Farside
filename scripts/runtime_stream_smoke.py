#!/usr/bin/env python3
"""Run the real Farside stream E2E in a disposable, tmpfs-backed Compose project."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = [
    "docker", "compose",
    "-f", str(ROOT / "runtime/compose.yaml"),
    "-f", str(ROOT / "runtime/compose.ephemeral-smoke.yaml"),
]


def command(args: list[str], *, capture: bool = False, timeout: int = 180,
            environment: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        args, cwd=ROOT, text=True, check=True, timeout=timeout,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=environment,
    )
    return result.stdout if capture else ""


def choose_subnet() -> ipaddress.IPv4Network:
    networks: list[ipaddress.IPv4Network] = []
    ids = command(["docker", "network", "ls", "-q"], capture=True).split()
    if ids:
        for network in json.loads(command(["docker", "network", "inspect", *ids], capture=True)):
            for block in network.get("IPAM", {}).get("Config") or []:
                if block.get("Subnet"):
                    parsed = ipaddress.ip_network(block["Subnet"], strict=False)
                    if isinstance(parsed, ipaddress.IPv4Network):
                        networks.append(parsed)
    try:
        routes = json.loads(command(["ip", "-j", "-4", "route"], capture=True, timeout=10))
        for route in routes:
            destination = route.get("dst")
            if destination and destination != "default":
                parsed = ipaddress.ip_network(destination, strict=False)
                if isinstance(parsed, ipaddress.IPv4Network):
                    networks.append(parsed)
    except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
        pass

    candidates = [
        ipaddress.ip_network(f"172.{second}.{third}.0/24")
        for second in range(20, 32)
        for third in range(1, 255)
    ]
    secrets.SystemRandom().shuffle(candidates)
    for candidate in candidates:
        if not any(candidate.overlaps(existing) for existing in networks):
            return candidate
    raise RuntimeError("could not find an unused private /24 for the disposable Compose network")


def reserve_loopback_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def compose(project: str, env_file: Path, *args: str, capture: bool = False, timeout: int = 180) -> str:
    return command(
        [*COMPOSE[:2], "--project-name", project, "--env-file", str(env_file), *COMPOSE[2:], *args],
        capture=capture,
        timeout=timeout,
    )


def assert_no_labeled_resources(project: str) -> None:
    for resource, command_args in (
        ("container", ["docker", "ps", "-aq"]),
        ("volume", ["docker", "volume", "ls", "-q"]),
        ("network", ["docker", "network", "ls", "-q"]),
    ):
        ids = command([*command_args, "--filter", f"label=com.docker.compose.project={project}"], capture=True).split()
        if ids:
            raise RuntimeError(f"disposable Compose {resource}s remain after cleanup: {ids}")


def remove_test_images(project: str) -> None:
    tags = [f"{project}-{service}:local" for service in ("web", "egress", "firefox", "broker")]
    present = []
    for tag in tags:
        result = subprocess.run(["docker", "image", "inspect", tag], capture_output=True, text=True, check=False)
        if result.returncode == 0:
            present.append(tag)
    if present:
        command(["docker", "image", "rm", *present], timeout=60)


def snapshot_existing_farside() -> set[str]:
    ids = command([
        "docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=farside-runtime",
    ], capture=True).split()
    return set(ids)


def verify_existing_farside_unchanged(before: set[str]) -> None:
    after = snapshot_existing_farside()
    if after != before:
        raise RuntimeError("the pre-existing farside-runtime container set changed during the smoke")


def prepare_files(root: Path, project: str, subnet: ipaddress.IPv4Network, port: int) -> tuple[Path, dict[str, str]]:
    profile_placeholder = root / "unused-profile-bind-source"
    profile_placeholder.mkdir(mode=0o700)
    passwords = {
        "FARSIDE_TEST_USER": "stream-owner",
        "FARSIDE_TEST_PASSWORD": secrets.token_hex(24),
        "FARSIDE_TEST_USER_2": "stream-other",
        "FARSIDE_TEST_PASSWORD_2": secrets.token_hex(24),
    }
    users = []
    for name_key, password_key in (("FARSIDE_TEST_USER", "FARSIDE_TEST_PASSWORD"),
                                   ("FARSIDE_TEST_USER_2", "FARSIDE_TEST_PASSWORD_2")):
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(passwords[password_key].encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
        encoded = "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()
        users.append({"username": passwords[name_key], "passwordHash": encoded})

    users_path = root / "users.json"
    users_path.write_text(json.dumps(users, separators=(",", ":")), encoding="utf-8")
    users_path.chmod(0o600)
    env_values = {
        "FARSIDE_PROJECT_NAME": project,
        "FARSIDE_PORT": str(port),
        "FARSIDE_PROFILE_STORE_DIR": str(profile_placeholder),
        "FARSIDE_USERS_FILE": str(users_path),
        "FARSIDE_STREAM_MASTER_TOKEN": secrets.token_urlsafe(48),
        "FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT": os.environ.get("FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT", "110"),
        "FARSIDE_PUBLIC_ORIGIN": f"http://127.0.0.1:{port}",
        "FARSIDE_COOKIE_SECURE": "false",
        "FARSIDE_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
        "FARSIDE_PROFILE_VOLUME": f"{project}-firefox-config",
        "FARSIDE_IPC_VOLUME": f"{project}-ipc",
        "FARSIDE_DATA_VOLUME": f"{project}-broker-data",
        "FARSIDE_NETWORK_NAME": f"{project}-network",
        "FARSIDE_SUBNET": str(subnet),
        "FARSIDE_EGRESS_IP": str(subnet.network_address + 2),
        "FARSIDE_WEB_IP": str(subnet.network_address + 3),
        "FARSIDE_BROKER_IP": str(subnet.network_address + 4),
    }
    env_path = root / "runtime.env"
    env_path.write_text("".join(f"{key}={value}\n" for key, value in env_values.items()), encoding="utf-8")
    env_path.chmod(0o600)
    return env_path, passwords


def audit_rendered_config(project: str, env_path: Path, port: int, subnet: ipaddress.IPv4Network) -> None:
    config = json.loads(compose(project, env_path, "config", "--format", "json", capture=True, timeout=20))
    if config.get("name") != project:
        raise RuntimeError("rendered Compose project name did not match the unique disposable name")
    services = config.get("services", {})
    browser = services.get("browser", {})
    egress = services.get("egress", {})
    if browser.get("image") != f"{project}-firefox:local" or browser.get("network_mode") != "service:egress":
        raise RuntimeError("disposable Firefox service image or network namespace is not isolated as expected")
    if egress.get("restart") != "unless-stopped":
        raise RuntimeError("egress firewall controller has no host-restart policy")
    tmpfs = browser.get("tmpfs", [])
    if not any("/farside-data" in str(entry) and "size=1073741824" in str(entry) for entry in tmpfs):
        raise RuntimeError("browser profile data is not backed by the expected 1 GiB tmpfs")
    browser_mounts = browser.get("volumes", [])
    if any(mount.get("target") == "/farside-data" for mount in browser_mounts if isinstance(mount, dict)):
        raise RuntimeError("browser profile path unexpectedly has a persistent volume or host bind mount")
    port_bindings = services.get("web", {}).get("ports", [])
    if len(port_bindings) != 1 or port_bindings[0].get("published") != str(port) or port_bindings[0].get("host_ip") != "127.0.0.1":
        raise RuntimeError("disposable web gateway is not bound solely to the selected loopback port")
    network = config.get("networks", {}).get("browser_net", {})
    subnets = [item.get("subnet") for item in network.get("ipam", {}).get("config", [])]
    if str(subnet) not in subnets or network.get("name") != f"{project}-network":
        raise RuntimeError("browser network does not have its unique audited name and subnet")
    for name, service in services.items():
        if service.get("privileged"):
            raise RuntimeError(f"unexpected privileged Compose service: {name}")


def wait_for_web(port: int, timeout: int = 180) -> None:
    deadline = time.monotonic() + timeout
    last_error = "not attempted"
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as client:
                client.sendall(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                response = client.recv(512)
                if b" 200 " in response:
                    return
                last_error = response.decode("latin1", "replace")[:160]
        except OSError as exc:
            last_error = str(exc)
        time.sleep(1)
    raise RuntimeError(f"disposable Nginx health endpoint did not become ready: {last_error}")


def verify_broker_healthy(project: str, env_path: Path) -> None:
    broker_id = compose(project, env_path, "ps", "-q", "broker", capture=True, timeout=20).strip()
    if not broker_id:
        raise RuntimeError("disposable broker container is missing after the real-browser smoke")
    status = command([
        "docker", "inspect", "--format", "{{.State.Health.Status}}", broker_id,
    ], capture=True, timeout=10).strip()
    if status != "healthy":
        health = command([
            "docker", "inspect", "--format", "{{json .State.Health}}", broker_id,
        ], capture=True, timeout=10)
        raise RuntimeError(f"disposable broker health did not recover after real-browser smoke: {health}")


def verify_egress_boundary(project: str, env_path: Path,
                           subnet: ipaddress.IPv4Network) -> None:
    egress_id = compose(project, env_path, "ps", "-q", "egress", capture=True, timeout=20).strip()
    browser_id = compose(project, env_path, "ps", "-q", "browser", capture=True, timeout=20).strip()
    broker_id = compose(project, env_path, "ps", "-q", "broker", capture=True, timeout=20).strip()
    if not egress_id or not browser_id or not broker_id:
        raise RuntimeError("disposable egress, browser, or broker container is missing")
    policy = command([
        "docker", "inspect", "--format", "{{.HostConfig.RestartPolicy.Name}}", egress_id,
    ], capture=True, timeout=10).strip()
    if policy != "unless-stopped":
        raise RuntimeError(f"running egress container restart policy is {policy!r}, expected 'unless-stopped'")

    namespace_probe = "import os; print(os.stat('/proc/self/ns/net').st_ino)"
    egress_namespace = command(
        ["docker", "exec", egress_id, "python3", "-c", namespace_probe], capture=True, timeout=10,
    ).strip()
    browser_namespace = command(
        ["docker", "exec", browser_id, "python3", "-c", namespace_probe], capture=True, timeout=10,
    ).strip()
    if not egress_namespace or egress_namespace != browser_namespace:
        raise RuntimeError("Firefox no longer shares the egress sidecar's network namespace")

    public_probe = (
        "import urllib.request; "
        "opener=urllib.request.build_opener(urllib.request.ProxyHandler({})); "
        "response=opener.open('https://example.com/',timeout=10); "
        "print(response.status); "
        "raise SystemExit(0 if response.status == 200 else 1)"
    )
    public_result = subprocess.run(
        ["docker", "exec", browser_id, "python3", "-c", public_probe],
        capture_output=True, text=True, check=False, timeout=15,
    )
    if public_result.returncode != 0:
        raise RuntimeError(
            "Firefox shared egress namespace failed its direct HTTPS positive control: "
            f"{public_result.stdout.strip() or public_result.stderr.strip()}"
        )

    # The browser image includes Python. Probe the disposable web gateway's
    # private bridge address from Firefox's shared egress namespace. A real
    # browser navigation/search has already proved public egress in this same
    # runtime smoke, so a refused connection here is the private-network rule.
    private_gateway = str(subnet.network_address + 3)
    probe = (
        "import socket,sys; "
        f"target=({private_gateway!r},8080); "
        "s=socket.socket(); s.settimeout(2); "
    )
    positive_control = subprocess.run(
        ["docker", "exec", broker_id, "python3", "-c", probe + "s.connect(target)"],
        capture_output=True, text=True, check=False, timeout=10,
    )
    if positive_control.returncode != 0:
        raise RuntimeError(
            "the private gateway was not reachable from the broker positive-control namespace: "
            f"{positive_control.stderr.strip()}"
        )
    blocked_probe = (
        probe
        + "\ntry: s.connect(target)\nexcept OSError as exc: print(type(exc).__name__); sys.exit(0)\n"
        + "sys.exit(1)"
    )
    result = subprocess.run(
        ["docker", "exec", browser_id, "python3", "-c", blocked_probe],
        capture_output=True, text=True, check=False, timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "Firefox network namespace reached the private web gateway "
            f"({result.stdout.strip() or result.stderr.strip()})"
        )
    print("Egress policy blocks the disposable private gateway after real public browsing.")


def verify_egress_process_recovery(project: str, env_path: Path) -> None:
    """Crash the disposable sidecar's init and prove Docker restores its firewall."""
    egress_id = compose(project, env_path, "ps", "-q", "egress", capture=True, timeout=20).strip()
    if not egress_id:
        raise RuntimeError("disposable egress container is missing before recovery check")

    def inspect_state() -> tuple[int, str, str]:
        raw = command([
            "docker", "inspect", "--format",
            "{{.RestartCount}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
            egress_id,
        ], capture=True, timeout=10).strip()
        fields = raw.split()
        if len(fields) != 3:
            raise RuntimeError(f"unexpected disposable egress state response: {raw!r}")
        return int(fields[0]), fields[1], fields[2]

    restart_count, state, health = inspect_state()
    if state != "running" or health != "healthy":
        raise RuntimeError(f"egress must be healthy before recovery test; state={state}, health={health}")

    # PID 1 cannot be killed from its own PID namespace. Use a tracked,
    # networkless helper with only CAP_KILL; it verifies the target cgroup and
    # process identity around pidfd acquisition before signaling that pidfd.
    inspection = json.loads(command(["docker", "inspect", egress_id], capture=True, timeout=10))[0]
    labels = inspection.get("Config", {}).get("Labels") or {}
    container_id = str(inspection.get("Id") or "")
    host_pid = int(inspection.get("State", {}).get("Pid") or 0)
    if (labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.service") != "egress"
            or len(container_id) != 64 or host_pid <= 0):
        raise RuntimeError("egress crash target is not the expected uniquely labeled disposable container")

    helper_image = f"{project}-broker:local"
    helper_name = f"{project}-host-crash-helper"
    existing_helper = subprocess.run(
        ["docker", "inspect", helper_name], capture_output=True, text=True, check=False, timeout=10,
    )
    if existing_helper.returncode == 0:
        raise RuntimeError("refusing to reuse an existing host-crash helper container name")
    if "no such object" not in (existing_helper.stderr + existing_helper.stdout).casefold():
        raise RuntimeError("could not verify host-crash helper name is unused")

    helper_code = (
        "import os,pathlib,signal,sys\n"
        "pid=int(sys.argv[1]); token=sys.argv[2]\n"
        "if not hasattr(os,'pidfd_open') or not hasattr(signal,'pidfd_send_signal'):\n"
        "    raise SystemExit('pidfd signaling is unavailable')\n"
        "proc=pathlib.Path('/proc')/str(pid)\n"
        "def identity():\n"
        "    cgroup=(proc/'cgroup').read_text(encoding='ascii')\n"
        "    comm=(proc/'comm').read_text(encoding='ascii').strip()\n"
        "    if token not in cgroup or comm != 'python3':\n"
        "        raise SystemExit('target is not init of the exact disposable egress container')\n"
        "    return cgroup,comm\n"
        "before=identity()\n"
        "fd=os.pidfd_open(pid,0)\n"
        "try:\n"
        "    if identity()!=before:\n"
        "        raise SystemExit('target identity changed during pidfd acquisition')\n"
        "    signal.pidfd_send_signal(fd,signal.SIGKILL)\n"
        "finally:\n"
        "    os.close(fd)\n"
    )
    helper_labels = [
        f"com.farside.smoke.project={project}",
        f"com.docker.compose.project={project}",
        "com.docker.compose.service=host-crash-helper",
    ]
    browser_before = compose(project, env_path, "ps", "-q", "browser", capture=True, timeout=20).strip()
    if not browser_before:
        raise RuntimeError("disposable browser container is missing before recovery check")
    watchdog_command = [
        sys.executable, str(ROOT / "runtime" / "egress_watchdog.py"),
        "--project", project, "--env-file", str(env_path),
        "--compose-file", str(ROOT / "runtime" / "compose.yaml"),
        "--compose-file", str(ROOT / "runtime" / "compose.ephemeral-smoke.yaml"),
        "--interval", "0.5",
    ]
    watchdog = subprocess.Popen(
        watchdog_command,
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    helper_error: BaseException | None = None
    try:
        time.sleep(1)
        if watchdog.poll() is not None:
            raise RuntimeError(f"egress recovery watchdog exited during startup ({watchdog.returncode})")
        crashed = subprocess.run(
            ["docker", "run", "--detach", "--name", helper_name,
             *[f"--label={label}" for label in helper_labels],
             "--network", "none", "--read-only", "--pid=host", "--cap-drop=ALL", "--cap-add=KILL",
             "--security-opt", "no-new-privileges:true", "--user", "0:0", helper_image,
             "python3", "-c", helper_code, str(host_pid), container_id],
            capture_output=True, text=True, check=False, timeout=20,
        )
        if crashed.returncode != 0:
            raise RuntimeError(
                "could not start the verified disposable egress signal helper: "
                f"{crashed.stderr.strip() or crashed.stdout.strip()}"
            )
        helper_status = command(["docker", "wait", helper_name], capture=True, timeout=20).strip()
        if helper_status != "0":
            raise RuntimeError(f"disposable egress signal helper exited with status {helper_status!r}")

        deadline = time.monotonic() + 75
        last = "unknown"
        while time.monotonic() < deadline:
            try:
                current_count, current_state, current_health = inspect_state()
            except subprocess.CalledProcessError as exc:
                last = (exc.stderr or exc.stdout or str(exc)).strip()
                time.sleep(1)
                continue
            last = f"restart_count={current_count}, state={current_state}, health={current_health}"
            current_browser = compose(project, env_path, "ps", "-q", "browser", capture=True, timeout=20).strip()
            if (current_count > restart_count and current_state == "running" and current_health == "healthy"
                    and current_browser and current_browser != browser_before):
                namespace_probe = "import os; print(os.stat('/proc/self/ns/net').st_ino)"
                try:
                    egress_namespace = command(
                        ["docker", "exec", egress_id, "python3", "-c", namespace_probe],
                        capture=True, timeout=10,
                    ).strip()
                    browser_namespace = command(
                        ["docker", "exec", current_browser, "python3", "-c", namespace_probe],
                        capture=True, timeout=10,
                    ).strip()
                except subprocess.CalledProcessError:
                    time.sleep(1)
                    continue
                if not egress_namespace or egress_namespace != browser_namespace:
                    last = "browser container recreated but has not joined the current egress namespace"
                    time.sleep(1)
                    continue
                table = subprocess.run(
                    ["docker", "exec", egress_id, "nft", "list", "table", "inet", "farside_egress"],
                    capture_output=True, text=True, check=False, timeout=10,
                )
                if table.returncode != 0:
                    raise RuntimeError("restarted egress sidecar is healthy but its firewall table is missing")
                try:
                    verify_broker_healthy(project, env_path)
                except RuntimeError:
                    last = "Firefox network namespace restored; waiting for broker/worker readiness"
                    time.sleep(1)
                    continue
                print(
                    "Unexpected egress PID 1 exit recovered: "
                    f"Docker restart count {restart_count}->{current_count}; browser reattached; "
                    "firewall table and broker health restored."
                )
                return
            time.sleep(1)
        raise RuntimeError(f"disposable egress/browser recovery did not complete within 75 seconds ({last})")
    except BaseException as exc:
        helper_error = exc
        raise
    finally:
        watchdog.terminate()
        try:
            watchdog.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(watchdog.pid, signal.SIGKILL)
            watchdog.wait(timeout=5)
        removed = subprocess.run(
            ["docker", "rm", "--force", helper_name],
            capture_output=True, text=True, check=False, timeout=15,
        )
        still_exists = subprocess.run(
            ["docker", "inspect", helper_name],
            capture_output=True, text=True, check=False, timeout=10,
        )
        missing = "no such object" in (still_exists.stderr + still_exists.stdout).casefold()
        if removed.returncode != 0 and not missing:
            cleanup_error = RuntimeError("could not remove the tracked egress crash helper")
            if helper_error is None:
                raise cleanup_error
            print(str(cleanup_error), file=sys.stderr)
        if still_exists.returncode == 0 or not missing:
            cleanup_error = RuntimeError("could not verify tracked egress crash helper cleanup")
            if helper_error is None:
                raise cleanup_error
            print(str(cleanup_error), file=sys.stderr)


def set_users_file_owner(project: str, users_path: Path) -> None:
    helper_image = f"{project}-broker:local"
    command([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "FOWNER",
        "--security-opt", "no-new-privileges:true",
        "--user", "0:0", "--mount", f"type=bind,source={users_path},target=/users.json",
        helper_image, "python3", "-c", "import os; os.chown('/users.json',10001,10001); os.chmod('/users.json',0o600)",
    ], timeout=30)


def main() -> int:
    project = f"farside-stream-smoke-{secrets.token_hex(5)}"
    original_farside = snapshot_existing_farside()
    root = Path(tempfile.mkdtemp(prefix="farside-stream-smoke-"))
    root.chmod(0o700)
    env_path: Path | None = None
    original_error: BaseException | None = None
    try:
        subnet = choose_subnet()
        port = reserve_loopback_port()
        env_path, passwords = prepare_files(root, project, subnet, port)
        labeled = command([
            "docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}",
        ], capture=True).split()
        if labeled:
            raise RuntimeError("unique disposable Compose project already has labeled containers")
        for service in ("web", "egress", "firefox", "broker"):
            image = f"{project}-{service}:local"
            if subprocess.run(["docker", "image", "inspect", image], capture_output=True, check=False).returncode == 0:
                raise RuntimeError("generated test image tag unexpectedly exists already")

        audit_rendered_config(project, env_path, port, subnet)
        # Keep long image builds observable instead of buffering all progress
        # until the 15-minute build timeout or completion.
        compose(project, env_path, "build", timeout=900)
        set_users_file_owner(project, root / "users.json")
        # Avoid clobbering a service that starts on the port after initial selection.
        with socket.socket() as guard:
            guard.bind(("127.0.0.1", port))
        try:
            compose(project, env_path, "up", "--detach", "--wait", "--wait-timeout", "180",
                    capture=True, timeout=240)
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                print(exc.stdout, file=sys.stdout)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
            try:
                logs = compose(project, env_path, "logs", "--no-color", "--tail", "80", capture=True, timeout=20)
                print("Disposable Compose startup diagnostics:\n" + logs, file=sys.stderr)
            except BaseException as diagnostic_error:
                print(f"Could not collect startup diagnostics: {diagnostic_error}", file=sys.stderr)
            raise
        wait_for_web(port)
        playwright_environment = os.environ.copy()
        playwright_environment.update(passwords)
        playwright_environment["FARSIDE_RUNTIME_URL"] = f"http://127.0.0.1:{port}"
        playwright_environment["FARSIDE_TEST_PROJECT_NAME"] = project
        e2e_command = ["npm", "run", "runtime:e2e"]
        grep = os.environ.get("FARSIDE_STREAM_SMOKE_GREP")
        if grep:
            e2e_command.extend(["--", "--grep", grep])
        try:
            test_output = command(
                e2e_command, capture=True, timeout=480,
                environment=playwright_environment,
            )
            print(test_output)
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                print(exc.stdout, file=sys.stdout)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
            try:
                logs = compose(project, env_path, "logs", "--no-color", "browser", "broker", capture=True, timeout=20)
                # Include the browser/broker startup and rejection path without
                # persisting credentials or the full environment dump emitted
                # by the upstream Firefox image.
                secrets_to_redact = [value for key, value in
                                     (line.split("=", 1) for line in env_path.read_text().splitlines()
                                      if "=" in line)
                                     if "TOKEN" in key or "PASSWORD" in key]
                relevant = []
                for line in logs.splitlines():
                    if "ephemeral Firefox worker environment:" in line:
                        continue
                    if not any(marker in line.casefold() for marker in
                               ("worker", "firefox", "selkies", "startup", "rejected", "error", "failed")):
                        continue
                    for secret in secrets_to_redact:
                        line = line.replace(secret, "[REDACTED]")
                    relevant.append(line)
                artifact_dir = ROOT / "test-results"
                artifact_dir.mkdir(exist_ok=True)
                diagnostic_file = artifact_dir / f"{project}-browser-diagnostics.log"
                diagnostic_file.write_text("\n".join(relevant[-24:]) + "\n", encoding="utf-8")
                print(f"Focused disposable browser diagnostics saved to {diagnostic_file}", file=sys.stderr)
                print("Disposable browser diagnostics:\n" + "\n".join(relevant[-24:]), file=sys.stderr)
            except BaseException as diagnostic_error:
                print(f"Could not collect disposable browser diagnostics: {diagnostic_error}", file=sys.stderr)
            raise
        verify_broker_healthy(project, env_path)
        verify_egress_boundary(project, env_path, subnet)
        verify_egress_process_recovery(project, env_path)
        verify_egress_boundary(project, env_path, subnet)
        verify_existing_farside_unchanged(original_farside)
        print(f"Real broker/Firefox/Selkies/Nginx stream smoke passed in isolated project {project}.")
        return 0
    except BaseException as exc:
        original_error = exc
        raise
    finally:
        cleanup_error: BaseException | None = None
        if env_path is not None:
            try:
                compose(project, env_path, "down", "--volumes", "--remove-orphans", "--timeout", "10", capture=True, timeout=90)
            except BaseException as exc:
                cleanup_error = exc
        try:
            assert_no_labeled_resources(project)
            verify_existing_farside_unchanged(original_farside)
            remove_test_images(project)
        except BaseException as exc:
            cleanup_error = cleanup_error or exc
        shutil.rmtree(root, ignore_errors=False)
        if cleanup_error is not None:
            if original_error is not None:
                print(f"cleanup also failed: {cleanup_error}", file=sys.stderr)
            else:
                raise cleanup_error


if __name__ == "__main__":
    raise SystemExit(main())
