#!/usr/bin/env bash
set -euo pipefail

test_root="$(mktemp -d /tmp/farside-ublock-controller.XXXXXX)"
image="farside/ublock-controller:${test_root##*.}"
cleanup_test_root() {
  docker image rm "$image" >/dev/null 2>&1 || true
  python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$test_root"
}
trap cleanup_test_root EXIT

mkdir -m 0700 "$test_root/extensions"
printf '%s\n' '{"policies":{}}' > "$test_root/policies.json"
chmod 0444 "$test_root/policies.json"
chmod 0555 "$test_root/extensions"

docker build --target firefox-egress-integration \
  -t "$image" -f runtime/Dockerfile .

run_case() {
  docker run --rm --network none --cap-add NET_ADMIN \
    --add-host stargate-farside-filter-probe.google.com:127.0.0.1 \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
    --tmpfs /t:rw,nosuid,nodev,size=64m,mode=1777 -e HOME=/tmp -e TMPDIR=/t \
    -v "$test_root/policies.json:/usr/lib/firefox/distribution/policies.json:ro" \
    -v "$test_root/extensions:/usr/lib/firefox/distribution/extensions:ro" \
    -v "$PWD/runtime/test_ublock_controller_integration.py:/test_ublock_controller_integration.py:ro" \
    -v "$PWD/runtime/ublock_test_display.py:/ublock_test_display.py:ro" \
    --entrypoint python3 "$image" \
    /test_ublock_controller_integration.py --case "$1"
}

run_case inactive-cache
run_case stale-active-cache
