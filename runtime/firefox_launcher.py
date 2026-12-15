#!/usr/bin/env python3
"""Apply the browser filesystem policy in a single-threaded process, then exec Firefox."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from firefox_sandbox import apply_firefox_filesystem_sandbox


def wait_for_worker_authorization(stream) -> None:
    """Do not run the browser until the parent has durably recorded its PID."""
    if stream.readline(16) != b"launch\n":
        raise SystemExit("Firefox launch was not authorized by the session worker")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("expected profile path and startup URL")
    profile = Path(sys.argv[1])
    if not profile.is_absolute() or not profile.is_dir() or profile.is_symlink():
        raise SystemExit("Firefox profile must be an existing absolute directory")
    startup_url = sys.argv[2]
    wait_for_worker_authorization(sys.stdin.buffer)
    apply_firefox_filesystem_sandbox(str(profile))
    os.execvpe("/usr/bin/firefox", ["/usr/bin/firefox", "--no-remote", "--profile", str(profile), startup_url], os.environ)


if __name__ == "__main__":
    main()
