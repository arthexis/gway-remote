#!/bin/bash
# Trusted GWay main workflow only. No application checkout on bastion.
set -euo pipefail
[[ $# == 2 && $(hostname -s) == gway-001 ]] || exit 2
for sha in "$@"; do [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2; done
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 ocpp-abb-1 "bash -s -- '$1' '$2'" <<'ABB'
set -euo pipefail
[[ $(hostname -s) == ocpp-abb-1 && $(id -un) == ubuntu ]] || exit 2
gway=$1; target=$2
for sha in "$gway" "$target"; do [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2; done
umask 077
state="$HOME/.local/state"
[[ -d "$state" && ! -L "$state" && ! -L "$state/arthexis-main-reconcile.lock" ]] || exit 2
exec 8>>"$state/arthexis-main-reconcile.lock"
flock -n 8 || exit 3
fingerprint() {
    for svc in ocpp-csms ocpp-csms-diagnose ocpp-reports-collector ocpp-reports-csms-reader ocpp-reports-ingest ocpp-reports-dashboard ocpp-reports-dashboard-admin ocpp-reports-dashboard-audi ocpp-reports-lcd-hook nginx; do
        systemctl is-active --quiet "$svc.service" || return 1
        systemctl show "$svc.service" -p Id -p MainPID -p ExecMainStartTimestampMonotonic
    done
    readlink -f /opt/ocpp-reports/current
}
before=$(fingerprint)
sudo -n test ! -e /opt/arthexis/.activation-pending
systemctl is-active --quiet arthexis.service
active=$(readlink -f /opt/arthexis/current)
[[ "$active" =~ ^/opt/arthexis/releases/[a-f0-9]{40}/source$ ]] || exit 4
if [[ "$active" == "/opt/arthexis/releases/$target/source" ]]; then
    curl --noproxy '*' --max-time 5 -fsS -H 'Host: arthexis.com' http://127.0.0.1:8888/health/
    echo "Already active: $target"
    exit 0
fi
# Check outstanding receipts, then hold the shared legacy lock while staging.
# The broker itself reacquires the lock for installation.
exec 9>>"$state/ocpp-abb-1-deploy.lock"
flock -n 9 || exit 3
python3 -I -B - "$target" check <<'PY'
import json, sys, pathlib
sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
from gway_remote.mcp_deployment_broker import request_status, STATE_DIR
for p in STATE_DIR.glob("request-*.json"):
    if p.is_symlink():
        raise RuntimeError("unsafe receipt")
    data=json.loads(p.read_text())
    row=request_status(data["application"], data["request_id"])
    if row["state"] not in {"succeeded", "failed"}:
        raise RuntimeError("unresolved deployment receipt; owner reconciliation required")
PY
sudo -n /bin/bash -s -- "$gway" "$target" <<'ROOT'
set -euo pipefail
umask 077
src=$(mktemp -d /root/abb-auto-stage.XXXXXXXX)
trap 'rm -rf -- "$src"' EXIT
git clone -q --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$src"
[[ "$(git -C "$src" rev-parse HEAD)" == "$1" ]] || exit 4
reports=$(python3 -c 'import json; print(json.load(open("/etc/gway-remote/abb-deployments.json"))["applications"]["ocpp_reports"])')
[[ "$reports" =~ ^[a-f0-9]{40}$ ]] || exit 4
python3 -B "$src/scripts/verify-exec-relay-policy.py" --user ubuntu
stage=(python3 -B "$src/scripts/stage-abb-deployments.py" --expected-gway-revision "$1" --arthexis-revision "$2" --reports-revision "$reports" --preserve-reports)
"${stage[@]}"
"${stage[@]}" --apply
ROOT
flock -u 9
exec 9>&-
# The local owner uses the same durable node-owned broker as MCP, with a
# stable request ID per target SHA. Never launch another request on rerun.
python3 -I -B - "$target" <<'PY'
import hashlib, json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
from gway_remote.mcp_deployment_broker import accept, request_status, preview
target=sys.argv[1]
rid=hashlib.sha256(("arthexis-main-v1:"+target).encode()).hexdigest()[:32]
assert preview("arthexis")["revision"] == target
row=accept("arthexis",rid,expected_revision=target)
deadline=time.monotonic()+1860
while True:
    if row.get("revision") != target or row.get("request_id") != rid:
        raise RuntimeError("receipt binding mismatch")
    print(json.dumps(row,sort_keys=True),flush=True)
    if row["state"] == "succeeded":
        if row.get("exit_code") != 0:
            raise RuntimeError("invalid success receipt")
        break
    if row["state"] in {"failed","uncertain"} or time.monotonic() >= deadline:
        raise RuntimeError("deployment not accepted; reconcile existing receipt")
    time.sleep(5)
    row=request_status("arthexis",rid)
PY
[[ $(readlink -f /opt/arthexis/current) == "/opt/arthexis/releases/$target/source" ]]
systemctl is-active --quiet arthexis.service
sudo -n test ! -e /opt/arthexis/.activation-pending
curl --noproxy '*' --max-time 5 -fsS -H 'Host: arthexis.com' http://127.0.0.1:8888/health/
[[ "$(fingerprint)" == "$before" ]] || { echo "OCPP service baseline changed" >&2; exit 5; }
echo "ARTHEXIS_MAIN_DEPLOYMENT_ACCEPTED $target"
ABB
