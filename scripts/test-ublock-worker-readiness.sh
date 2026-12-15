#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image="farside/ublock-readiness-$BASHPID-$RANDOM:local"
test_root="$(mktemp -d /tmp/farside-ublock-readiness.XXXXXX)"
cleanup() {
  docker image rm "$image" >/dev/null 2>&1 || true
  python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$test_root"
}
trap cleanup EXIT

mkdir -m 0555 "$test_root/extensions"
printf '%s\n' '{"policies":{}}' > "$test_root/policies.json"
chmod 0444 "$test_root/policies.json"
docker build --target firefox-runtime -t "$image" -f "$root/runtime/Dockerfile" "$root"

run_probe() {
  local script="$1"
  shift
  docker run --rm --network none \
    --add-host stargate-farside-filter-probe.google.com:127.0.0.1 \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
    --tmpfs /t:rw,nosuid,nodev,size=64m,mode=1777 \
    -e HOME=/tmp -e TMPDIR=/t -e PYTHONPATH=/usr/local/bin \
    --mount "type=bind,src=$root/runtime/$script,dst=/$script,readonly" \
    --mount "type=bind,src=$root/runtime/ublock_test_display.py,dst=/ublock_test_display.py,readonly" \
    --mount "type=bind,src=$root/runtime/session_worker.py,dst=/session_worker.py,readonly" \
    "$@" --entrypoint python3 "$image" "/$script" "${probe_args[@]}"
}

probe_args=()
run_probe test_ublock_worker_readiness.py

without_ublock=(
  --mount "type=bind,src=$test_root/policies.json,dst=/usr/lib/firefox/distribution/policies.json,readonly"
  --mount "type=bind,src=$test_root/extensions,dst=/usr/lib/firefox/distribution/extensions,readonly"
)
probe_args=(--expect-filter-gate-failure)
run_probe test_ublock_worker_readiness.py "${without_ublock[@]}"
probe_args=(--expect-tracker-loaded)
run_probe test_ublock_startup_gate.py "${without_ublock[@]}"
