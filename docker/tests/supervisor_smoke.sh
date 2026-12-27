#!/usr/bin/env bash
# Exercise the image contract without attaching Home Assistant or a real account.
set -euo pipefail
image="guotrace-app-test:${GITHUB_RUN_ID:-$$}"
docker build -t "$image" .
container=$(docker create --init -v /data -p 127.0.0.1:18446:8443 "$image")
trap 'docker rm -fv "$container" >/dev/null' EXIT
temp=$(mktemp -d)
python - "$temp/options.json" <<'PY'
import json, secrets, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(dict(lan_ip="192.168.1.20",web_port=18446,
                                            web_origin="https://parcel.example.test,https://mirror.example.test:9443",
                                            admin_password=secrets.token_urlsafe(24))))
PY
docker cp "$temp/options.json" "$container:/data/options.json"
for round in 1 2; do
  docker start "$container" >/dev/null
  # Docker can accept a TCP connection while Python is still preparing TLS.
  if ! curl -fksS --retry 15 --retry-all-errors --retry-delay 1 --max-time 4 \
      -o "$temp/health" https://127.0.0.1:18446/health; then
    docker logs "$container"
    exit 1
  fi
  python - "$temp" <<'PY'
import json, ssl, sys, urllib.request
from pathlib import Path
temp = Path(sys.argv[1])
version = json.loads(Path("bridge/custom_components/guotrace_bridge/manifest.json").read_bytes())["version"]
assert json.loads((temp/"health").read_bytes()) == dict(status="ok",version=version)
origin = "https://127.0.0.1:18446"
headers = {"Origin":origin, "Content-Type":"application/json", "X-GuoTrace":"1"}
def call(name, payload):
    req = urllib.request.Request(origin+"/api/"+name,json.dumps(payload).encode(),headers)
    with urllib.request.urlopen(req,context=ssl._create_unverified_context(),timeout=4) as resp:
        if resp.headers.get("Set-Cookie"):
            headers["Cookie"] = resp.headers["Set-Cookie"].split(";")[0]
        return json.load(resp)
assert call("unlock",{"key":json.loads((temp/"options.json").read_bytes())["admin_password"]})["ok"]
info = call("list",{})["updates"]
assert info["supervisor"] and not info["auto"] and info["current"] == version
for target in ("parcel.example.test", "mirror.example.test:9443"):
    headers.update(Host=target, Origin="https://"+target)
    assert call("ha_status", {})["local_address"] == "https://192.168.1.20:18446"
PY
  docker exec -i "$container" python - <<'PY'
from pathlib import Path
servers = []
for process in Path("/proc").glob("[0-9]*"):
    try:
        if b"/app/server.py" in (process/"cmdline").read_bytes().split(b"\0"):
            servers.append((process/"status").read_text().split("Uid:")[1].splitlines()[0].split())
    except FileNotFoundError:
        continue
assert servers == [["12001"]*4], servers
print("Non-root HTTPS service verified")
PY
  docker exec -i -u 12001:12001 -e GT_DATA=/data/guotrace "$container" python - <<'PY'
import os, asyncio, subprocess
from pathlib import Path
from workspace import Workspace
from engine.providers import _profile_parent
flow = Workspace(Path(os.environ['GT_DATA']), 'test', 'jd', 'web', 'example', '')
flow.directory.mkdir(mode=0o700)
try:
    (flow.directory/'test-only').write_text('authorized')
    parent = _profile_parent(os.geteuid(), os.getegid())
    worker = Path('engine/browser.py').read_text() + """
from pathlib import Path
profile = Path(profile_dir(sys.argv[1], sys.argv[2]))
assert (profile/'test-only').read_text() == 'authorized'
"""
    subprocess.run(['/usr/bin/python3', '-I', '-c', worker, parent, flow.profile], check=True)
    assert not (Path('/data')/flow.directory.name).exists()
    print('JD authorization and isolated reader share the Supervisor profile')
finally:
    asyncio.run(flow.close())
PY
  fingerprint=$(docker exec "$container" sha256sum /data/guotrace/local.crt)
  if [[ "$round" = 1 ]]; then
    original="$fingerprint"
    docker stop "$container" >/dev/null
  else
    test "$original" = "$fingerprint"
  fi
done
