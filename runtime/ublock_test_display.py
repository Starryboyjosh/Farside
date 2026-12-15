"""Start an authenticated X display for disposable uBlock probes."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from unittest.mock import patch


@contextmanager
def authenticated_display(display=":99"):
    if not display.startswith(":") or not display[1:].isascii() or not display[1:].isdigit():
        raise ValueError("display must be a local numeric X display")
    xvfb = Path("/opt/selkies/libexec/selkies/Xvfb")
    if not xvfb.is_file():
        xvfb = Path("/usr/bin/Xvfb")
    socket = Path(f"/tmp/.X11-unix/X{display[1:]}")
    with tempfile.TemporaryDirectory(prefix="xauth-") as directory:
        authority = Path(directory) / "Xauthority"
        authority.touch(mode=0o600)
        subprocess.run(
            ["xauth", "-f", authority, "source", "-"],
            input=f"add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n",
            text=True, check=True, timeout=5,
        )
        if not authority.stat().st_size:
            raise RuntimeError("xauth did not write the display cookie")
        with tempfile.TemporaryFile() as log:
            server = subprocess.Popen(
                [xvfb, display, "-screen", "0", "1280x800x24", "-nolisten", "tcp", "-auth", authority],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )
            try:
                deadline = time.monotonic() + 10
                with patch.dict(os.environ, DISPLAY=display, XAUTHORITY=str(authority)):
                    while server.poll() is None and time.monotonic() < deadline:
                        if socket.exists() and subprocess.run(
                            ["xdotool", "getdisplaygeometry"], capture_output=True, timeout=2,
                        ).returncode == 0:
                            break
                        time.sleep(0.1)
                    else:
                        log.seek(0)
                        raise RuntimeError(f"X display {display} did not become ready: {log.read(4096).decode(errors='replace')}")
                    yield
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)
