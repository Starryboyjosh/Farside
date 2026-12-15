#!/usr/bin/env python3
"""Run the persistent-profile acceptance test in an isolated bounded store."""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import secrets
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from runtime_stream_smoke import (
    ROOT,
    assert_no_labeled_resources,
    choose_subnet,
    reserve_loopback_port,
    set_users_file_owner,
    snapshot_existing_farside,
    verify_existing_farside_unchanged,
)

BASE_COMPOSE = ROOT / "runtime" / "compose.yaml"
PROFILE_COMPOSE = ROOT / "runtime" / "compose.profile-e2e.yaml"
PROFILE_SIZE_MIB = 2048
PROFILE_RESERVE_BYTES = 4 * 1024**3
MAX_XPI_BYTES = 32 * 1024**2
HELPER_CLEANUP_FAILED = False
ACCEPTANCE_PROCESS: subprocess.Popen[str] | None = None


def process_group_exists(process_group: int) -> bool:
    try:
        os.killpg(process_group, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_acceptance_process_group(grace_seconds: float = 3.0) -> None:
    """Stop and reap npm/Playwright descendants before touching test resources."""
    global ACCEPTANCE_PROCESS, HELPER_CLEANUP_FAILED
    process = ACCEPTANCE_PROCESS
    if process is None:
        return
    process_group = process.pid  # start_new_session makes the leader its process-group ID
    try:
        if process_group_exists(process_group):
            os.killpg(process_group, signal.SIGTERM)
            deadline = time.monotonic() + grace_seconds
            while time.monotonic() < deadline and process_group_exists(process_group):
                time.sleep(0.1)
        if process_group_exists(process_group):
            os.killpg(process_group, signal.SIGKILL)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process_group, signal.SIGKILL)
            process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process_group_exists(process_group):
            time.sleep(0.1)
        if process_group_exists(process_group):
            HELPER_CLEANUP_FAILED = True
            raise RuntimeError(f"acceptance process group {process_group} remains alive; preserving profile store")
        ACCEPTANCE_PROCESS = None
    except BaseException:
        HELPER_CLEANUP_FAILED = True
        raise


def run_acceptance(args: list[str], *, env: dict[str, str], timeout: int) -> str:
    """Run Playwright in a dedicated process group with bounded descendant cleanup."""
    global ACCEPTANCE_PROCESS
    process = subprocess.Popen(
        args, cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    ACCEPTANCE_PROCESS = process
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException:
        terminate_acceptance_process_group()
        raise
    # The leader may exit while an npm/Playwright child remains in its group.
    terminate_acceptance_process_group()
    if process.returncode != 0:
        raise subprocess.CalledProcessError(process.returncode, args, output=stdout, stderr=stderr)
    return stdout


def clean_environment() -> dict[str, str]:
    """Prevent ambient FARSIDE_* values from overriding the generated test env."""
    return {key: value for key, value in os.environ.items() if not key.startswith("FARSIDE_")}


def run(args: list[str], *, env: dict[str, str], capture: bool = False,
        timeout: int = 180) -> str:
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        text=True,
        check=True,
        timeout=timeout,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    return result.stdout if capture else ""


def compose(project: str, env_path: Path, env: dict[str, str], *args: str,
            capture: bool = False, timeout: int = 180) -> str:
    return run([
        "docker", "compose", "--project-name", project, "--env-file", str(env_path),
        "-f", str(BASE_COMPOSE), "-f", str(PROFILE_COMPOSE), *args,
    ], env=env, capture=capture, timeout=timeout)


def run_named_helper(project: str, name: str, args: list[str], *, env: dict[str, str], timeout: int) -> None:
    """Run a privileged helper with a daemon-visible name and confirmed cleanup."""
    global HELPER_CLEANUP_FAILED
    helper_error: BaseException | None = None
    try:
        run(["docker", "run", "--detach", "--name", name,
             "--label", f"com.farside.smoke.project={project}", *args], env=env, timeout=30)
        result = run(["docker", "wait", name], env=env, capture=True, timeout=timeout).strip()
        if result != "0":
            logs = subprocess.run(["docker", "logs", name], env=env, text=True,
                                  capture_output=True, check=False, timeout=15)
            raise RuntimeError(f"disposable helper {name} exited {result}: {logs.stdout}\n{logs.stderr}")
    except BaseException as exc:
        helper_error = exc
        raise
    finally:
        # A timed-out docker CLI does not imply the daemon-side container stopped.
        # Force-remove by the unique name and verify absence before storage cleanup.
        HELPER_CLEANUP_FAILED = True
        cleanup_error: RuntimeError | None = None
        try:
            removed = subprocess.run(["docker", "rm", "--force", name], env=env, text=True,
                                     capture_output=True, check=False, timeout=30)
            inspected = subprocess.run(["docker", "inspect", name], env=env, text=True,
                                       capture_output=True, check=False, timeout=15)
            inspected_error = inspected.stderr.lower()
            removed_error = removed.stderr.lower()
            if inspected.returncode == 0:
                cleanup_error = RuntimeError(f"disposable helper {name} still exists after forced removal")
            elif "no such object" not in inspected_error and "no such container" not in inspected_error:
                cleanup_error = RuntimeError(f"could not verify disposable helper {name} is gone: {inspected.stderr}")
            elif removed.returncode != 0 and "no such container" not in removed_error and "no such object" not in removed_error:
                cleanup_error = RuntimeError(f"could not confirm removal of disposable helper {name}: {removed.stderr}")
            else:
                HELPER_CLEANUP_FAILED = False
        except BaseException as exc:
            cleanup_error = RuntimeError(f"could not verify disposable helper {name} cleanup: {exc}")
        if cleanup_error is not None:
            if helper_error is not None:
                raise cleanup_error from helper_error
            raise cleanup_error


def cleanup_project_helpers(project: str, env: dict[str, str]) -> None:
    """Remove and verify every project-tagged helper before profile-store cleanup."""
    global HELPER_CLEANUP_FAILED
    HELPER_CLEANUP_FAILED = True
    label = f"com.farside.smoke.project={project}"
    listed = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={label}"],
                            env=env, text=True, capture_output=True, check=False, timeout=15)
    if listed.returncode != 0:
        raise RuntimeError(f"could not enumerate disposable helpers: {listed.stderr}")
    ids = listed.stdout.split()
    if ids:
        removed = subprocess.run(["docker", "rm", "--force", *ids], env=env, text=True,
                                 capture_output=True, check=False, timeout=30)
        if removed.returncode != 0:
            raise RuntimeError(f"could not stop disposable helpers: {removed.stderr}")
    verified = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={label}"],
                              env=env, text=True, capture_output=True, check=False, timeout=15)
    if verified.returncode != 0 or verified.stdout.split():
        raise RuntimeError(f"disposable helper cleanup remains unverified: {verified.stderr or verified.stdout}")
    HELPER_CLEANUP_FAILED = False


def wait_for_web(port: int, env: dict[str, str], timeout: int = 180) -> None:
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + timeout
    last_error = "not attempted"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except (OSError, urllib.error.URLError) as exc:
            last_error = str(exc)
        time.sleep(1)
    raise RuntimeError(f"disposable production gateway did not become ready: {last_error}")


def available_memory_bytes() -> int:
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    return 0


def create_profile_store(project: str, store_root: Path, browser_image: str,
                         env: dict[str, str]) -> None:
    """Use a temporary privileged helper; the Firefox service gets no mount capability."""
    run_named_helper(project, f"{project}-provision", [
        "--privileged", "--network", "none",
        "--entrypoint", "/bin/bash",
        "--mount", f"type=bind,source={ROOT / 'runtime'},target=/test/runtime,readonly",
        "-v", f"{store_root}:/test-store:rshared", "--",
        browser_image,
        "-c", f"bash /test/runtime/profile-store.sh create "
              f"/test-store/profile.img /test-store/profiles {PROFILE_SIZE_MIB}",
    ], env=env, timeout=90)


def is_ext4_mount(path: Path, env: dict[str, str]) -> bool:
    result = subprocess.run(
        ["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", str(path)],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == "ext4"


def remove_profile_store(project: str, store_root: Path, browser_image: str,
                         helper_image: str, env: dict[str, str]) -> None:
    mount_path = store_root / "profiles"
    if is_ext4_mount(mount_path, env):
        run_named_helper(project, f"{project}-unmount", [
            "--privileged", "--network", "none",
            "--entrypoint", "/bin/bash",
            "--mount", f"type=bind,source={ROOT / 'runtime'},target=/test/runtime,readonly",
            "-v", f"{store_root}:/test-store:rshared", "--",
            browser_image, "-c", "bash /test/runtime/profile-store.sh unmount /test-store/profiles",
        ], env=env, timeout=45)
    if is_ext4_mount(mount_path, env):
        raise RuntimeError(f"refusing to remove still-mounted test profile store: {mount_path}")

    # A root helper is needed because the provisioner creates a root-owned
    # directory. The path is a per-run random child under /tmp and is checked
    # before it is passed into the container.
    expected = Path("/tmp") / project
    if store_root != expected or not project.startswith("farside-profile-e2e-"):
        raise RuntimeError("refusing to remove a profile store outside this run's unique /tmp path")
    run_named_helper(project, f"{project}-cleanup", [
        "--network", "none", "--user", "0:0",
        "-v", "/tmp:/host:rw", "--entrypoint", "python3", "--", helper_image, "-c",
        "import pathlib,shutil,sys; p=pathlib.Path('/host')/sys.argv[1]; "
        "assert p.parent==pathlib.Path('/host') and p.name.startswith('farside-profile-e2e-'); "
        "shutil.rmtree(p, ignore_errors=False) if p.exists() else None",
        project,
    ], env=env, timeout=30)
    if store_root.exists():
        raise RuntimeError(f"test profile store directory remains after cleanup: {store_root}")


def audit_compose(project: str, env_path: Path, env: dict[str, str],
                  store: Path, port: int, subnet: str,
                  signed_xpi: tuple[Path, str] | None = None) -> None:
    rendered = json.loads(compose(project, env_path, env, "config", "--format", "json", capture=True, timeout=30))
    if rendered.get("name") != project:
        raise RuntimeError("rendered Compose project differs from the unique test project")
    services = rendered.get("services", {})
    expected_images = {name: f"{project}-{name}:local" for name in ("web", "egress", "browser", "broker")}
    if any(services.get(name, {}).get("image") != image for name, image in expected_images.items()):
        raise RuntimeError("profile smoke would not use uniquely tagged test images")
    browser = services.get("browser", {})
    if browser.get("network_mode") != "service:egress":
        raise RuntimeError("profile smoke browser is not inside its dedicated egress network namespace")
    environment = browser.get("environment", {})
    if environment.get("FARSIDE_TABS_REQUIRED") != ("1" if signed_xpi else "0"):
        raise RuntimeError("rendered signed-XPI gate does not match the requested acceptance mode")
    if signed_xpi:
        xpi_path, sha256 = signed_xpi
        xpi_mounts = [item for item in browser.get("volumes", [])
                      if isinstance(item, dict) and item.get("target") == "/etc/farside/signed-tabs.xpi"]
        if (len(xpi_mounts) != 1 or xpi_mounts[0].get("type") != "bind"
                or xpi_mounts[0].get("source") != str(xpi_path)
                or xpi_mounts[0].get("read_only") is not True
                or environment.get("FARSIDE_TABS_SIGNED_XPI_SHA256") != sha256):
            raise RuntimeError("signed acceptance requires its pinned read-only XPI mount")
    profile_mounts = [
        item for item in browser.get("volumes", [])
        if isinstance(item, dict) and item.get("target") == "/farside-data"
    ]
    if len(profile_mounts) != 1 or profile_mounts[0].get("type") != "bind" \
            or Path(profile_mounts[0].get("source", "")).resolve() != store.resolve():
        raise RuntimeError("profile data is not bound to the dedicated ext4 test store")
    web_ports = services.get("web", {}).get("ports", [])
    if len(web_ports) != 1 or web_ports[0].get("published") != str(port) \
            or web_ports[0].get("host_ip") != "127.0.0.1":
        raise RuntimeError("test gateway is not bound only to its selected loopback port")
    network = rendered.get("networks", {}).get("browser_net", {})
    if network.get("name") != f"{project}-network" \
            or not any(item.get("subnet") == subnet for item in network.get("ipam", {}).get("config", [])):
        raise RuntimeError("profile smoke does not use its unique audited network")
    for name, service in services.items():
        if service.get("privileged"):
            raise RuntimeError(f"unexpected privileged application service: {name}")


def prepare_files(root: Path, project: str, subnet: str, port: int,
                  store: Path, signed_xpi: tuple[Path, str] | None = None) -> tuple[Path, dict[str, str]]:
    passwords = {
        "FARSIDE_TEST_USER": "profile-owner-one",
        "FARSIDE_TEST_PASSWORD": secrets.token_urlsafe(24),
        "FARSIDE_TEST_USER_2": "profile-owner-two",
        "FARSIDE_TEST_PASSWORD_2": secrets.token_urlsafe(24),
    }
    users = []
    for username_key, password_key in (("FARSIDE_TEST_USER", "FARSIDE_TEST_PASSWORD"),
                                       ("FARSIDE_TEST_USER_2", "FARSIDE_TEST_PASSWORD_2")):
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(passwords[password_key].encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
        password_hash = "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()
        users.append({"username": passwords[username_key], "passwordHash": password_hash})

    users_path = root / "users.json"
    users_path.write_text(json.dumps(users, separators=(",", ":")), encoding="utf-8")
    users_path.chmod(0o600)
    values = {
        "FARSIDE_PROJECT_NAME": project,
        "FARSIDE_PORT": str(port),
        "FARSIDE_PROFILE_STORE_DIR": str(store),
        "FARSIDE_PROFILE_SMOKE_TABS_REQUIRED": "1" if signed_xpi else "0",
        "FARSIDE_TABS_SIGNED_XPI": str(signed_xpi[0]) if signed_xpi else "/dev/null",
        "FARSIDE_TABS_SIGNED_XPI_SHA256": signed_xpi[1] if signed_xpi else "",
        "FARSIDE_USERS_FILE": str(users_path),
        "FARSIDE_STREAM_MASTER_TOKEN": secrets.token_urlsafe(48),
        "FARSIDE_PUBLIC_ORIGIN": f"http://127.0.0.1:{port}",
        "FARSIDE_COOKIE_SECURE": "false",
        "FARSIDE_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
        "FARSIDE_PROFILE_VOLUME": f"{project}-firefox-config",
        "FARSIDE_IPC_VOLUME": f"{project}-ipc",
        "FARSIDE_DATA_VOLUME": f"{project}-broker-data",
        "FARSIDE_NETWORK_NAME": f"{project}-network",
        "FARSIDE_SUBNET": subnet,
        "FARSIDE_EGRESS_IP": str(ipaddress.ip_network(subnet).network_address + 2),
        "FARSIDE_WEB_IP": str(ipaddress.ip_network(subnet).network_address + 3),
        "FARSIDE_BROKER_IP": str(ipaddress.ip_network(subnet).network_address + 4),
    }
    env_path = root / "runtime.env"
    env_path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    env_path.chmod(0o600)
    return env_path, passwords


def stage_signed_xpi(root: Path, artifact: Path, sha256: str,
                     env: dict[str, str]) -> tuple[Path, str]:
    if not artifact.is_file():
        raise ValueError("signed tabs XPI must be a regular file")
    with artifact.open("rb") as source:
        payload = source.read(MAX_XPI_BYTES + 1)
    if len(payload) > MAX_XPI_BYTES:
        raise ValueError("signed tabs XPI exceeds the compressed archive limit")
    staged = root / "signed-tabs.xpi"
    staged.write_bytes(payload)
    staged.chmod(0o600)
    source_dir = ROOT / "runtime" / "tabs-extension"
    run([sys.executable, str(source_dir / "verify_signed_xpi.py"), str(staged),
         "--source-dir", str(source_dir), "--sha256", sha256], env=env, timeout=15)
    return staged, sha256


def main(artifact: tuple[Path, str] | None = None) -> int:
    project = f"farside-profile-e2e-{secrets.token_hex(5)}"
    store_root = Path("/tmp") / project
    store = store_root / "profiles"
    images = {name: f"{project}-{name}:local" for name in ("web", "egress", "browser", "broker")}
    env = clean_environment()
    root = Path(tempfile.mkdtemp(prefix="farside-profile-run-"))
    root.chmod(0o700)
    env_path: Path | None = None
    store_created = False
    original_error: BaseException | None = None
    try:
        signed_xpi = stage_signed_xpi(root, *artifact, env) if artifact else None
        original_farside = snapshot_existing_farside()
        if store_root.exists():
            raise RuntimeError("random profile store path unexpectedly exists")
        if shutil.disk_usage("/tmp").free < PROFILE_RESERVE_BYTES:
            raise RuntimeError("/tmp needs at least 4 GiB free before creating the 2 GiB bounded profile store")
        if available_memory_bytes() < PROFILE_RESERVE_BYTES:
            raise RuntimeError("at least 4 GiB host memory must be available for the tmpfs-backed profile image")
        subnet = str(choose_subnet())
        port = reserve_loopback_port()
        env_path, passwords = prepare_files(root, project, subnet, port, store, signed_xpi)
        labeled = run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"], env=env, capture=True).split()
        if labeled:
            raise RuntimeError("random profile acceptance project already has labeled containers")
        for image in images.values():
            exists = subprocess.run(["docker", "image", "inspect", image], env=env, capture_output=True, check=False)
            if exists.returncode == 0:
                raise RuntimeError("random profile acceptance image tag already exists")

        audit_compose(project, env_path, env, store, port, subnet, signed_xpi)
        compose(project, env_path, env, "build", timeout=900)
        set_users_file_owner(project, root / "users.json")
        create_profile_store(project, store_root, images["browser"], env)
        store_created = True
        if not is_ext4_mount(store, env):
            raise RuntimeError("the shared profile store mount was not visible in the host namespace")
        verify = run(["python3", str(ROOT / "runtime/profile_store.py"), "verify", str(store)], env=env, capture=True, timeout=20)
        print(f"Disposable profile store verified: {verify.strip()}")
        with socket.socket() as guard:
            guard.bind(("127.0.0.1", port))
        try:
            compose(project, env_path, env, "up", "--detach", "--wait", "--wait-timeout", "180", timeout=240)
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                print(exc.stdout)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
            raise
        wait_for_web(port, env)
        test_env = dict(env)
        test_env.update(passwords)
        test_env.update({
            "FARSIDE_RUNTIME_URL": f"http://127.0.0.1:{port}",
            "FARSIDE_TEST_PROFILE_STORE_DIR": str(store),
            "FARSIDE_TEST_COMPOSE_PROJECT": project,
            "FARSIDE_TEST_BROWSER_CONTAINER": f"{project}-browser-1",
            "FARSIDE_TEST_BROWSER_IMAGE": images["browser"],
            "FARSIDE_TEST_SIGNED_TABS": "1" if signed_xpi else "0",
        })
        try:
            output = run_acceptance(["npm", "run", "runtime:profiles:e2e"], env=test_env, timeout=600)
            print(output)
        except subprocess.CalledProcessError as exc:
            if exc.stdout:
                print(exc.stdout)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
            logs = subprocess.run([
                "docker", "compose", "--project-name", project, "--env-file", str(env_path),
                "-f", str(BASE_COMPOSE), "-f", str(PROFILE_COMPOSE),
                "logs", "--no-color", "--tail", "120", "browser", "egress", "broker", "web",
            ], cwd=ROOT, env=env, text=True, capture_output=True, check=False, timeout=30)
            print("Disposable runtime service logs before cleanup:")
            print(logs.stdout)
            if logs.stderr:
                print(logs.stderr, file=sys.stderr)
            raise
        verify_existing_farside_unchanged(original_farside)
        print(f"Persistent-profile acceptance passed in isolated project {project}.")
        return 0
    except BaseException as exc:
        original_error = exc
        raise
    finally:
        cleanup_error: BaseException | None = None
        if env_path is not None:
            try:
                terminate_acceptance_process_group()
                cleanup_project_helpers(project, env)
                compose(project, env_path, env, "down", "--volumes", "--remove-orphans", "--timeout", "10", capture=True, timeout=90)
                assert_no_labeled_resources(project)
                verify_existing_farside_unchanged(original_farside)
            except BaseException as exc:
                cleanup_error = exc
        if cleanup_error is None and HELPER_CLEANUP_FAILED:
            cleanup_error = RuntimeError("a privileged helper's termination could not be verified; preserving profile store")
        if cleanup_error is None and (store_created or store_root.exists()):
            try:
                remove_profile_store(project, store_root, images["browser"], images["broker"], env)
                store_created = False
            except BaseException as exc:
                cleanup_error = exc
        if cleanup_error is None:
            try:
                existing_images = [
                    image for image in images.values()
                    if subprocess.run(["docker", "image", "inspect", image], env=env,
                                      capture_output=True, check=False).returncode == 0
                ]
                if existing_images:
                    run(["docker", "image", "rm", *existing_images], env=env, timeout=60)
            except BaseException as exc:
                cleanup_error = exc
        if cleanup_error is not None:
            print(f"Disposable profile smoke cleanup incomplete; project={project}; store={store_root}; env={env_path}; reason={cleanup_error}", file=sys.stderr)
            if original_error is not None:
                print(f"Original failure: {original_error}", file=sys.stderr)
            else:
                raise cleanup_error
        else:
            shutil.rmtree(root, ignore_errors=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signed-tabs-xpi", type=Path)
    parser.add_argument("--signed-tabs-sha256")
    args = parser.parse_args()
    if (args.signed_tabs_xpi is None) != (args.signed_tabs_sha256 is None):
        parser.error("--signed-tabs-xpi and --signed-tabs-sha256 must be supplied together")
    artifact = (args.signed_tabs_xpi, args.signed_tabs_sha256) if args.signed_tabs_xpi else None
    raise SystemExit(main(artifact))
