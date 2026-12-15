#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
suffix="${BASHPID}-${RANDOM}"
network="farside-s6-egress-${suffix}"
egress="farside-s6-egress-holder-${suffix}"
browser="farside-s6-browser-${suffix}"
egress_image="farside/s6-egress-${suffix}:local"
browser_image="farside/s6-browser-${suffix}:local"
test_root="$(mktemp -d /tmp/farside-s6-egress.XXXXXX)"
policy_file="$root/runtime/egress.nft"
variant="${1:-production-policy}"
network_created=0
egress_created=0
browser_created=0

cleanup() {
  local result=$?
  if (( browser_created )); then
    browser_log="$test_root/browser.log"
    rtk proxy docker logs "$browser" > "$browser_log" 2>&1 || true
    rtk proxy rg -n 'navigation target|TCP snapshot|uBlock probe (started|passed|did not pass)|uBlock probe counts|worker rejection|probe windows' "$browser_log" || true
    if ! rtk proxy rg -q 'TCP snapshot' "$browser_log"; then
      echo "No TCP snapshot line in browser log; final lines follow:"
      rtk proxy tail -n 40 "$browser_log"
    fi
    rtk docker rm -f "$browser" >/dev/null 2>&1 || true
  fi
  if (( egress_created )); then
    if [[ "$variant" == "trace" ]]; then
      rtk docker exec "$egress" python3 -c 'from pathlib import Path; import re,collections; p=Path("/tmp/nft-trace.log"); lines=p.read_text(errors="replace").splitlines() if p.exists() else []; rows={}; ids=[]
for line in lines:
 m=re.search(r"trace id (\S+) inet farside_egress (?:input|output) packet:",line)
 if m: rows[m.group(1)]=[line]; ids.append(m.group(1)); continue
 m=re.search(r"trace id (\S+) inet farside_egress (?:input|output) (?:rule|policy)",line)
 if m and m.group(1) in rows: rows[m.group(1)].append(line)
packets=[row[0] for row in rows.values() if row]
counts=collections.Counter()
for line in packets:
 host=re.search(r"ip daddr (\S+)",line); proto=re.search(r"ip protocol (tcp|udp)",line); port=re.search(r"(?:tcp|udp) dport (\d+)",line)
 if host and proto and port: counts[(host.group(1),proto.group(1),port.group(1))]+=1
outside=[line for line in packets if "ip daddr 127." not in line and "ip daddr 172." not in line]
drops=["\n".join(row) for row in rows.values() if any("verdict drop" in item or "policy drop" in item for item in row)]
print("traced browser packet destinations/protocols/ports:",counts,"traced_flows:",len(rows))
dns=["\\n".join(row) for row in rows.values() if row and "127.0.0.11" in row[0]]
print("Docker-resolver trace rows:",*dns,sep="\\n")
print("non-loopback packets:",*outside[-20:],sep="\n")
print("dropped traced flows:",*drops[-20:],sep="\n")' || true
    fi
    rtk docker logs --tail 40 "$egress" || true
    rtk docker rm -f "$egress" >/dev/null 2>&1 || true
  fi
  if (( network_created )); then
    rtk docker network rm "$network" >/dev/null 2>&1 || true
  fi
  rtk docker image rm "$browser_image" "$egress_image" >/dev/null 2>&1 || true
  rtk proxy rm -rf "$test_root"
  exit "$result"
}
trap cleanup EXIT

if [[ "$variant" == "permissive" ]]; then
  policy_file="$test_root/egress.nft"
  cat > "$policy_file" <<'NFT'
table inet farside_egress {
  set browser_loopback_window {
    type ipv4_addr . inet_service
    flags timeout
    timeout 165s
  }
  chain input {
    type filter hook input priority 0; policy accept;
  }
  chain output {
    type filter hook output priority 0; policy accept;
  }
}
NFT
elif [[ "$variant" == "trace" ]]; then
  policy_file="$test_root/egress-trace.nft"
  rtk proxy python3 -c 'from pathlib import Path; import sys; s=Path(sys.argv[1]).read_text(); output="chain output {\n    type filter hook output priority 0; policy accept;"; input="chain input {\n    type filter hook input priority 0; policy drop;"; assert output in s and input in s; s=s.replace(output,output+"\n    meta nftrace set 1",1); s=s.replace(input,input+"\n    meta nftrace set 1",1); Path(sys.argv[2]).write_text(s)' "$root/runtime/egress.nft" "$policy_file"
elif [[ "$variant" == "x11-loopback" ]]; then
  policy_file="$test_root/egress-x11.nft"
  rtk proxy python3 -c 'from pathlib import Path; import sys; s=Path(sys.argv[1]).read_text(); marker="    oifname \"lo\" meta skuid 911 drop"; rule="    oifname \"lo\" meta skuid 911 ip6 daddr ::1 tcp dport 6001 accept\n"+marker; assert s.count(marker)==1; Path(sys.argv[2]).write_text(s.replace(marker,rule,1))' "$root/runtime/egress.nft" "$policy_file"
elif [[ "$variant" != "production-policy" ]]; then
  echo "expected variant: production-policy, permissive, trace, or x11-loopback" >&2
  exit 2
fi

rtk proxy python3 -c 'import pathlib,secrets,sys; pathlib.Path(sys.argv[1]).write_text(secrets.token_urlsafe(48)+"\n")' "$test_root/token"
IFS= read -r synthetic_token < "$test_root/token"
FARSIDE_PROFILE_STORE_DIR=/tmp/unmounted-profile \
FARSIDE_USERS_FILE=/tmp/unmounted-users.json \
FARSIDE_PUBLIC_ORIGIN=https://farside.test \
FARSIDE_STREAM_MASTER_TOKEN="$synthetic_token" \
FARSIDE_ALLOWED_ORIGINS=https://farside.test \
FARSIDE_PROFILE_VOLUME=s6-egress-profile \
FARSIDE_IPC_VOLUME=s6-egress-ipc \
FARSIDE_DATA_VOLUME=s6-egress-data \
FARSIDE_NETWORK_NAME=s6-egress-network \
FARSIDE_SUBNET=172.30.20.0/24 \
FARSIDE_EGRESS_IP=172.30.20.2 \
FARSIDE_WEB_IP=172.30.20.3 \
FARSIDE_BROKER_IP=172.30.20.4 \
  rtk docker compose -f "$root/runtime/compose.yaml" config --format json > "$test_root/compose.json"
probe_timeout="${FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT:-20}"
if ! [[ "$probe_timeout" =~ ^([1-9][0-9]?|110)$ ]]; then
  echo "FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT must be an integer from 1 to 110" >&2
  exit 2
fi
rtk proxy python3 -c 'import json,pathlib,sys; d=json.loads(pathlib.Path(sys.argv[1]).read_text()); e=d["services"]["browser"]["environment"]; e["FARSIDE_STREAM_SMOKE_PROBE_TIMEOUT"]=sys.argv[3]; e["FARSIDE_TABS_REQUIRED"]="0"; pathlib.Path(sys.argv[2]).write_text("".join(f"{k}={v}\n" for k,v in e.items()))' "$test_root/compose.json" "$test_root/browser.env" "$probe_timeout"

rtk docker build --target egress-runtime -t "$egress_image" -f "$root/runtime/Dockerfile" "$root"
rtk docker build --target firefox-ephemeral-stream-smoke -t "$browser_image" -f "$root/runtime/Dockerfile" "$root"
rtk docker run --rm --network none --entrypoint python3 "$browser_image" -c \
  'from pathlib import Path; p=Path("/usr/local/bin/farside-session-worker-ephemeral"); s=p.read_text(); assert "failure TCP snapshot" in s and "navigation target:" in s; print("ephemeral diagnostics image check passed")'

# Let Docker allocate an isolated bridge subnet, then assign the egress address
# the production nft template expects. Firefox joins this container's netns.
rtk docker network create --label stargate.farside.test=s6-shared-egress "$network" >/dev/null
network_created=1
rtk docker network inspect "$network" --format '{{json .IPAM.Config}}' > "$test_root/ipam.json"
read -r subnet egress_ip web_ip < <(rtk proxy python3 -c 'import ipaddress,json,pathlib,sys; d=json.loads(pathlib.Path(sys.argv[1]).read_text()); n=ipaddress.ip_network(d[0]["Subnet"]); print(n, n.network_address+2, n.network_address+3)' "$test_root/ipam.json")

rtk docker run --detach --name "$egress" --label stargate.farside.test=s6-shared-egress \
  --network "$network" --ip "$egress_ip" --add-host stargate-farside-filter-probe.google.com:127.0.0.1 \
  --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW \
  --security-opt no-new-privileges:true --read-only \
  --tmpfs /run:rw,nosuid,nodev,size=64m --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  --tmpfs /var/tmp:rw,nosuid,nodev,size=64m \
  --dns 1.1.1.1 --dns 8.8.8.8 \
  -e FARSIDE_EGRESS_IP="$egress_ip" -e FARSIDE_WEB_IP="$web_ip" \
  -v "$policy_file:/etc/farside/egress.nft:ro" \
  "$egress_image" >/dev/null
egress_created=1

deadline=$((SECONDS + 20))
until rtk docker exec "$egress" python3 -c 'import socket; s=socket.create_connection(("127.0.0.1",3031),1); s.close()' >/dev/null 2>&1; do
  if (( SECONDS >= deadline )); then
    echo "disposable egress sidecar controller did not become ready" >&2
    exit 1
  fi
  rtk sleep 1
done

if [[ "$variant" == "trace" ]]; then
  # Keep the trace collector attached to a detached Docker exec process. A
  # shell-backgrounded child can be reaped when `docker exec` exits, leaving a
  # misleading empty trace even though Firefox generated packets.
  rtk docker exec --detach "$egress" sh -c 'exec nft monitor trace >/tmp/nft-trace.log 2>&1' >/dev/null
fi

rtk docker run --detach --name "$browser" --label stargate.farside.test=s6-shared-egress \
  --network "container:$egress" --env-file "$test_root/browser.env" \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --cap-add SETGID --cap-add SETUID --cap-add KILL \
  --security-opt no-new-privileges:true --shm-size=1g \
  --tmpfs /config:rw,nosuid,nodev,size=64m,mode=0755 \
  --tmpfs /farside-data:rw,nosuid,nodev,size=1g,mode=0755 \
  --tmpfs /run:rw,nosuid,nodev,exec,size=64m,mode=0755 \
  --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --tmpfs /var/tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  -e DISPLAY=:1 -e FARSIDE_BROKER_UID=10001 \
  --entrypoint /init "$browser_image" >/dev/null
browser_created=1

deadline=$((SECONDS + 60))
until rtk docker exec "$browser" test -S /run/farside/session.sock >/dev/null 2>&1; do
  if ! rtk docker inspect "$browser" --format '{{.State.Running}}' | rg -q '^true$'; then
    rtk docker logs --tail 80 "$browser"
    exit 1
  fi
  if (( SECONDS >= deadline )); then
    echo "shared-netns s6 worker socket did not become ready" >&2
    exit 1
  fi
  rtk sleep 1
done

# Diagnostic only: compare direct filter-list reachability from Firefox's UID
# in the exact shared network namespace. Do not write to the browser profile.
rtk docker exec --user 911:911 "$browser" python3 -c \
  'import urllib.error,urllib.request; u="https://easylist.to/easylist/easylist.txt"; q=urllib.request.Request(u,headers={"User-Agent":"Farside-egress-diagnostic/1.0"}); opener=urllib.request.build_opener(urllib.request.ProxyHandler({}));
try:
 r=opener.open(q,timeout=8); body=r.read(8*1024*1024+1); print("uid911 filter-list fetch:","status",r.status,"bytes",len(body),"bounded",len(body)<=8*1024*1024,"marker",b"||google.com/pagead/landing?" in body); raise SystemExit(0 if r.status==200 and len(body)<=8*1024*1024 else 3)
except Exception as exc:
 print("uid911 filter-list fetch error:",type(exc).__name__,type(getattr(exc,"reason",None)).__name__); raise SystemExit(3)' \
  || { echo "uid911 filter-list fetch failed under variant: $variant" >&2; exit 3; }

rtk docker exec --user 10001:10001 -e PYTHONPATH=/usr/local/bin "$browser" python3 -c \
  'import json,socket; from probe_contract import WORKER_RPC_TIMEOUT_SECONDS; s=socket.socket(socket.AF_UNIX); s.settimeout(WORKER_RPC_TIMEOUT_SECONDS); s.connect("/run/farside/session.sock"); s.sendall(json.dumps({"op":"start","sessionId":"b"*32,"userId":"a"*64,"mode":"persistent","streamToken":"c"*43}).encode()+b"\n"); r=json.loads(s.recv(4096)); print(json.dumps(r,sort_keys=True)); raise SystemExit(0 if r.get("ok") else 2)'
rtk docker exec --user 10001:10001 "$browser" python3 -c \
  'import json,socket; s=socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect("/run/farside/session.sock"); s.sendall(json.dumps({"op":"stop","sessionId":"b"*32}).encode()+b"\n"); print(json.dumps(json.loads(s.recv(4096)),sort_keys=True))'
