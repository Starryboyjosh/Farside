#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
command_name=${1:-}
config=${2:-}

usage() {
  printf '%s\n' 'Usage: scripts/farside.sh check | {build,start,stop,status,remove} ENV_FILE' >&2
  exit 2
}

if [[ "$command_name" == check && $# -eq 1 ]]; then
  case "$(uname -s)/$(uname -m)" in
    Linux/x86_64|Linux/aarch64) ;;
    *) printf '%s\n' 'A Linux AMD64 or ARM64 host is required.' >&2; exit 1 ;;
  esac
  python3 - <<'PY'
import ctypes
import os
from pathlib import Path

libc = ctypes.CDLL(None, use_errno=True)
abi = libc.syscall(444, ctypes.c_void_p(), 0, 1)
if abi < 0:
    raise SystemExit(f"Landlock unavailable: {os.strerror(ctypes.get_errno())}")
if abi < 3:
    raise SystemExit(f"Landlock ABI {abi} is too old; Farside requires ABI 3 or newer.")
if not Path("/dev/loop-control").exists():
    raise SystemExit("Loop-device support is required for the bounded profile store.")
print(f"Landlock ABI {abi}; loop control is present.")
PY
  if [[ $(env -i PATH="$PATH" docker info --format '{{.MemoryLimit}}') != true ]]; then
    printf '%s\n' 'Docker memory limits must be available.' >&2
    exit 1
  fi
  env -i PATH="$PATH" docker compose version
  exit 0
fi

[[ $# -eq 2 && -f "$config" ]] || usage
compose=(env -i PATH="$PATH" docker compose --env-file "$config" -f "$repo/runtime/compose.yaml")
case "$command_name" in
  build) exec "${compose[@]}" build ;;
  start) exec "${compose[@]}" up -d --no-build --pull never --wait ;;
  stop) exec "${compose[@]}" stop ;;
  status) exec "${compose[@]}" ps --all ;;
  remove) exec "${compose[@]}" down ;;
  *) usage ;;
esac
