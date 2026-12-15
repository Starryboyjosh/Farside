#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
suffix="${BASHPID}-${RANDOM}"
container="farside-s6-readiness-${suffix}"
image="farside/s6-readiness-${suffix}:local"
test_root="$(mktemp -d /tmp/farside-s6-readiness.XXXXXX)"
container_started=0

cleanup() {
  local result=$?
  if (( container_started )); then
    rtk docker logs --tail 80 "$container" || true
    rtk docker rm -f "$container" >/dev/null 2>&1 || true
  fi
  rtk docker image rm "$image" >/dev/null 2>&1 || true
  rtk proxy rm -rf "$test_root"
  exit "$result"
}
trap cleanup EXIT

# Resolve the exact browser-service environment from Compose using only synthetic
# values. No other service is built or started by this harness.
rtk proxy python3 -c 'import pathlib,secrets,sys; pathlib.Path(sys.argv[1]).write_text(secrets.token_urlsafe(48)+"\n")' \
  "$test_root/token"
IFS= read -r synthetic_token < "$test_root/token"
FARSIDE_PROFILE_STORE_DIR=/tmp/unmounted-profile \
FARSIDE_USERS_FILE=/tmp/unmounted-users.json \
FARSIDE_PUBLIC_ORIGIN=https://farside.test \
FARSIDE_STREAM_MASTER_TOKEN="$synthetic_token" \
FARSIDE_ALLOWED_ORIGINS=https://farside.test \
FARSIDE_PROFILE_VOLUME=s6-test-profile \
FARSIDE_IPC_VOLUME=s6-test-ipc \
FARSIDE_DATA_VOLUME=s6-test-data \
FARSIDE_NETWORK_NAME=s6-test-network \
FARSIDE_SUBNET=172.30.20.0/24 \
FARSIDE_EGRESS_IP=172.30.20.2 \
FARSIDE_WEB_IP=172.30.20.3 \
FARSIDE_BROKER_IP=172.30.20.4 \
  rtk docker compose -f "$root/runtime/compose.yaml" config --format json > "$test_root/compose.json"
rtk proxy python3 -c 'import json,pathlib,sys; d=json.loads(pathlib.Path(sys.argv[1]).read_text()); e=d["services"]["browser"]["environment"]; e["FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT"]="20"; e["FARSIDE_TABS_REQUIRED"]="0"; pathlib.Path(sys.argv[2]).write_text("".join(f"{k}={v}\n" for k,v in e.items()))' \
  "$test_root/compose.json" "$test_root/browser.env"

rtk docker build --target firefox-ephemeral-stream-smoke -t "$image" -f "$root/runtime/Dockerfile" "$root"

rtk docker run --detach --name "$container" --label stargate.farside.test=s6-ublock-readiness \
  --network none --add-host stargate-farside-filter-probe.google.com:127.0.0.1 \
  --env-file "$test_root/browser.env" \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --cap-add SETGID --cap-add SETUID --cap-add KILL --cap-add NET_ADMIN \
  --security-opt no-new-privileges:true --shm-size=1g \
  --tmpfs /config:rw,nosuid,nodev,size=64m,mode=0755 \
  --tmpfs /farside-data:rw,nosuid,nodev,size=1g,mode=0755 \
  --tmpfs /run:rw,nosuid,nodev,exec,size=64m,mode=0755 \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --tmpfs /var/tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  -e DISPLAY=:1 -e FARSIDE_BROKER_UID=10001 \
  -v "$root/runtime/egress.nft:/etc/farside/egress.nft:ro" \
  -v "$root/runtime/egress_control.py:/usr/local/bin/egress_control.py:ro" \
  --entrypoint /bin/sh "$image" -c \
  'set -eu; nft -f /etc/farside/egress.nft; python3 /usr/local/bin/egress_control.py --host 127.0.0.1 --port 3031 >/tmp/egress-control.log 2>&1 & exec /init' >/dev/null
container_started=1

# Validate the policy from the disposable production-derived image, not only
# the source tree. firefox-ephemeral-stream-smoke inherits firefox-runtime.
rtk docker exec "$container" python3 -c \
  'import json,pathlib; p=pathlib.Path("/usr/lib/firefox/distribution/policies.json"); d=json.loads(p.read_text())["policies"]["PopupBlocking"]; assert d.get("Default") is True and d.get("Locked") is True and "Allow" not in d, d; print("packaged Firefox popup policy verified")'

deadline=$((SECONDS + 60))
until rtk docker exec "$container" test -S /run/farside/session.sock >/dev/null 2>&1; do
  if ! rtk docker inspect "$container" --format '{{.State.Running}}' | rg -q '^true$'; then
    rtk docker logs --tail 80 "$container"
    exit 1
  fi
  if (( SECONDS >= deadline )); then
    rtk docker logs --tail 80 "$container"
    echo "s6 worker socket did not become ready" >&2
    exit 1
  fi
  rtk sleep 1
done

rtk docker exec --user 10001:10001 -e PYTHONPATH=/usr/local/bin "$container" python3 -c \
  'import json,socket; from probe_contract import WORKER_RPC_TIMEOUT_SECONDS; p="/run/farside/session.sock"; s=socket.socket(socket.AF_UNIX); s.settimeout(WORKER_RPC_TIMEOUT_SECONDS); s.connect(p); s.sendall(json.dumps({"op":"start","sessionId":"b"*32,"userId":"a"*64,"mode":"persistent","streamToken":"c"*43}).encode()+b"\n"); r=json.loads(s.recv(4096)); print(json.dumps(r,sort_keys=True)); raise SystemExit(0 if r.get("ok") else 2)'

rtk docker exec --user 10001:10001 -e PYTHONPATH=/usr/local/bin "$container" python3 -c \
  'import json,socket; from probe_contract import WORKER_RPC_TIMEOUT_SECONDS; p="/run/farside/session.sock"; s=socket.socket(socket.AF_UNIX); s.settimeout(WORKER_RPC_TIMEOUT_SECONDS); s.connect(p); s.sendall(json.dumps({"op":"browser_action","sessionId":"b"*32,"action":"new-tab"}).encode()+b"\n"); r=json.loads(s.recv(4096)); print(json.dumps(r,sort_keys=True)); raise SystemExit(0 if r.get("ok") and r.get("performed") and r.get("action")=="new-tab" else 2)'

rtk docker exec --user 10001:10001 "$container" python3 -c \
  'import json,socket; p="/run/farside/session.sock"; s=socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(p); s.sendall(json.dumps({"op":"stop","sessionId":"b"*32}).encode()+b"\n"); print(json.dumps(json.loads(s.recv(4096)),sort_keys=True))'
