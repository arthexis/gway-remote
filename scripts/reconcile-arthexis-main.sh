#!/bin/bash
# Trusted GWay main workflow, executed directly on ABB.
set -euo pipefail
[[ $# -ge 2 && $# -le 6 ]] || exit 2
[[ $(hostname -s) == ocpp-abb-1 && $(id -un) == ubuntu && "$HOME" == /home/ubuntu ]] || exit 2
gway=$1; target=$2; retry=${3:-}; provider_only=${4:-0}; preview_only=${5:-0}; pair=${6:-0}
[[ "$pair" =~ ^[01]$ ]] || exit 2
if [[ "$pair" == 1 ]]; then
    [[ "$provider_only" == 0 && "$preview_only" == 0 && -z "$retry" ]] || exit 2
    [[ "$target" == a0690ea38ad3c5beb0e009fd43e41fef57939cf4 ]] || exit 4
fi
[[ "$provider_only" =~ ^[01]$ && ( "$provider_only" == 0 || -z "$retry" ) ]] || exit 2
[[ -z "$retry" || "$retry" =~ ^[a-f0-9]{32}$ ]] || exit 2
[[ "$gway" =~ ^[a-f0-9]{40}$ ]] || exit 2
if [[ "$provider_only" == 1 ]]; then
    [[ "$target" == active && "$preview_only" == 0 && "$pair" == 0 ]] || exit 2
else
    [[ "$target" =~ ^[a-f0-9]{40}$ ]] || exit 2
fi
[[ "$preview_only" =~ ^[01]$ ]] || exit 2
if [[ "$preview_only" == 1 ]]; then
    [[ "$provider_only" == 0 && -z "$retry" ]] || exit 2
    active=$(readlink -f /opt/arthexis/current)
    [[ "$active" =~ ^/opt/arthexis/releases/[a-f0-9]{40}/source$ ]] || exit 4
    systemctl is-active --quiet arthexis.service
    systemctl is-active --quiet ocpp-csms.service
    curl --noproxy '*' --max-time 5 -fsS -H 'Host: arthexis.com' http://127.0.0.1:8888/health/
    # Read only deployment pins and bounded store metadata, never application rows.
    sudo -n /usr/bin/python3 -I -B - <<'METADATA'
import json, os, pathlib, pwd, re, stat
pins = json.loads(pathlib.Path("/etc/gway-remote/abb-deployments.json").read_bytes())["applications"]
for name in ("arthexis", "ocpp_reports"):
    if not re.fullmatch("[a-f0-9]{40}", pins[name]):
        raise ValueError("invalid application pin")
    print("ABB_PIN", name, pins[name])
db = pathlib.Path("/var/lib/arthexis/db.sqlite3")
info = db.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid != pwd.getpwnam("arthexis").pw_uid:
    raise ValueError("unexpected store identity")
with db.open("rb") as stream:
    header = stream.read(20)
print("ABB_STORE", "bytes", info.st_size, "private", not bool(info.st_mode & 0o077),
      "standalone_header", header[18:] == bytes((1, 1)),
      "sidecars", any(os.path.lexists(str(db)+s) for s in ("-wal", "-shm", "-journal")),
      "reserved", os.path.lexists("/var/lib/arthexis-backups/transition-v4"))
METADATA
    printf '\nARTHEXIS_ABB_PREVIEW target=%s active=%s\n' "$target" "$active"
    exit 0
fi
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
sudo -n test ! -L /opt/arthexis/.activation-pending
systemctl is-active --quiet arthexis.service
active=$(readlink -f /opt/arthexis/current)
[[ "$active" =~ ^/opt/arthexis/releases/[a-f0-9]{40}/source$ ]] || exit 4
if [[ "$provider_only" == 1 || "$pair" == 1 ]]; then
    [[ ! -L "$state/ocpp-abb-1-deploy.lock" ]] || exit 2
    exec 9>>"$state/ocpp-abb-1-deploy.lock"
    flock -n 9 || exit 3
    [[ "$(readlink -f /opt/arthexis/current)" == "$active" ]] || exit 4
    if [[ "$provider_only" == 1 ]]; then
        target=${active%/source}
        target=${target##*/}
    fi
    [[ "$active" == "/opt/arthexis/releases/$target/source" ]] || exit 4
    python3 -I -B - "$target" "$provider_only" <<'PYDRAIN'
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
from gway_remote.mcp_deployment_broker import deployments_drained, request_status, STATE_DIR
metadata = sys.argv[2] == "1"
if metadata:
    import fcntl, os, stat
    from gway_remote.mcp_deployment_broker import cleanup_outstanding, LOCK_NAME, _private_state
    _private_state(STATE_DIR)
    locks = []
    for path in (STATE_DIR / LOCK_NAME, *STATE_DIR.glob(".request-lock-*")):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("invalid deployment lock")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or not os.path.samestat(info, path.lstat())):
            raise RuntimeError("unsafe deployment lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locks.append(fd)
    if cleanup_outstanding(STATE_DIR):
        raise RuntimeError("deployment cleanup pending")
    for path in STATE_DIR.glob("status-*.json"):
        if path.is_symlink() or json.loads(path.read_text()).get("state") not in {"succeeded", "failed"}:
            raise RuntimeError("unresolved deployment status")
elif not deployments_drained():
    raise RuntimeError("deployment cleanup pending")
for path in STATE_DIR.glob("request-*.json"):
    if path.is_symlink():
        raise RuntimeError("unsafe receipt")
    row = json.loads(path.read_text())
    receipt = request_status(row["application"], row["request_id"], worker_claim=metadata)
    if receipt["state"] not in {"succeeded", "failed"}:
        raise RuntimeError("unresolved deployment receipt")
    if (receipt.get("application") == "arthexis" and receipt.get("revision") == sys.argv[1]
            and receipt["state"] == "failed" and receipt.get("cleanup_verified") is not True):
        raise RuntimeError("active release failure lacks verified cleanup")
PYDRAIN
    if [[ "$pair" == 1 ]]; then
        sudo -n /bin/bash -s -- "$gway" "$target" <<'PAIR'
set -euo pipefail
umask 077
src=$(mktemp -d /root/abb-intercaller.XXXXXXXX)
trap 'rm -rf -- "$src"' EXIT
git clone -q --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$src"
[[ "$(git -C "$src" rev-parse HEAD)" == "$1" ]] || exit 4
[[ "$(git ls-remote https://github.com/arthexis/arthexis.git refs/heads/main | cut -f1)" == "$2" ]] || exit 4
/usr/bin/python3 -I -B "$src/deploy/abb/arthexis-intercaller.py" "$2"
PAIR
        [[ "$(fingerprint)" == "$before" ]]
        echo "ARTHEXIS_INTERCALLER_ACCEPTED $target $gway"
        exit 0
    fi
    app_before=$(systemctl show arthexis.service -p MainPID -p ExecMainStartTimestampMonotonic)
    sudo -n /bin/bash -s -- "$gway" "$target" <<'PROVIDER'
set -euo pipefail
umask 077
src=$(mktemp -d /root/abb-provider-reconcile.XXXXXXXX)
trap 'rm -rf -- "$src"' EXIT
git clone -q --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$src"
[[ "$(git -C "$src" rev-parse HEAD)" == "$1" ]] || exit 4
/usr/bin/ansible-playbook -i localhost, -c local "$src/deploy/abb/arthexis-provider-reconcile.yml" -e "arthexis_revision=$2"
PROVIDER
    [[ "$(fingerprint)" == "$before" ]]
    [[ "$(systemctl show arthexis.service -p MainPID -p ExecMainStartTimestampMonotonic)" == "$app_before" ]]
    [[ "$(readlink -f /opt/arthexis/current)" == "$active" ]] || exit 5
    python3 -I -B - "$target" <<'PYREADBACK'
import json, pathlib, stat, sys
target = sys.argv[1]
bridge = "/opt/arthexis/releases/" + target + "/source/scripts/drive-provider-bridge.py"
expected = {"source_id": "arthexis", "revision": target, "executable": bridge, "argv": [bridge]}
publication = bridge.replace("/drive-provider-", "/publications-provider-")
if pathlib.Path(publication).is_file():
    bridge = publication
manifest = pathlib.Path("/etc/gway-mcp-providers/arthexis.json")
info = manifest.lstat()
if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
        or json.loads(manifest.read_bytes()) != expected):
    raise RuntimeError("provider manifest readback failed")
PYREADBACK
    echo "ARTHEXIS_PROVIDER_RECONCILED $target"
    exit 0
fi
if [[ "$active" == "/opt/arthexis/releases/$target/source" ]]; then
    curl --noproxy '*' --max-time 5 -fsS -H 'Host: arthexis.com' http://127.0.0.1:8888/health/
    python3 -I -B - "$target" <<'PYMANIFEST'
import json, pathlib, stat, sys
target = sys.argv[1]
bridge = "/opt/arthexis/releases/" + target + "/source/scripts/drive-provider-bridge.py"
publication = bridge.replace("/drive-provider-", "/publications-provider-")
if pathlib.Path(publication).is_file():
    bridge = publication
manifest = pathlib.Path("/etc/gway-mcp-providers/arthexis.json")
if pathlib.Path(bridge).is_file():
    s = manifest.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
        raise RuntimeError("untrusted Arthexis provider manifest")
    legacy = {"source_id": "arthexis", "revision": target, "executable": bridge, "argv": [bridge]}
    if json.loads(manifest.read_text()) != legacy:
        raise RuntimeError("active provider manifest stale; owner reconciliation required")
elif manifest.exists() or manifest.is_symlink():
    raise RuntimeError("unexpected provider manifest; owner reconciliation required")
PYMANIFEST
    echo "Already active: $target"
    exit 0
fi
# Check outstanding receipts, then hold the shared legacy lock while staging.
# The broker itself reacquires the lock for installation.
exec 9>>"$state/ocpp-abb-1-deploy.lock"
flock -n 9 || exit 3
selection=$(python3 -I -B - "$target" "$retry" <<'PYRETRY'
import hashlib, json, sys, pathlib
sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
from gway_remote.mcp_deployment_broker import request_status, STATE_DIR
target, retry = sys.argv[1:]
rows = {}
for p in STATE_DIR.glob("request-*.json"):
    if p.is_symlink():
        raise RuntimeError("unsafe receipt")
    data=json.loads(p.read_text())
    row=request_status(data["application"], data["request_id"])
    rows[row["request_id"]] = row

def child(target, parent):
    return hashlib.sha256(("arthexis-main-retry-v1:"+target+":"+parent).encode()).hexdigest()[:32]

def select(rows, target, retry):
    rid=hashlib.sha256(("arthexis-main-v1:"+target).encode()).hexdigest()[:32]
    chain=[]
    while rid in rows:
        row=rows[rid]
        if row.get("application") != "arthexis" or row.get("revision") != target:
            raise RuntimeError("receipt binding mismatch")
        chain.append(rid)
        if len(chain)>100:
            raise RuntimeError("retry chain exceeds budget")
        next_id=child(target, rid)
        if next_id not in rows:
            break
        if row.get("state")!="failed" or row.get("cleanup_verified") is not True:
            raise RuntimeError("invalid retry predecessor")
        rid=next_id
    if retry:
        if retry not in chain:
            raise RuntimeError("retry is not in exact target chain")
        prior=rows[retry]
        if (prior.get("state")!="failed" or prior.get("cleanup_verified") is not True
                or type(prior.get("exit_code")) is not int or prior["exit_code"]==0):
            raise RuntimeError("retry requires terminal failure with verified cleanup")
        if retry != chain[-1]:
            if child(target, retry) != chain[-1]:
                raise RuntimeError("retry superseded by newer attempt")
            rid=child(target, retry)
        else:
            rid=child(target, retry)
    for other,row in rows.items():
        if row["state"] not in {"succeeded", "failed"} and other != rid:
            raise RuntimeError("unresolved deployment receipt; owner reconciliation required")
        if (row.get("application")=="arthexis" and row.get("revision")==target
                and other not in chain):
            raise RuntimeError("target has independent deployment receipt; review required")
        if row.get("revision")==target and row.get("application")=="arthexis" and row["state"]=="succeeded":
            raise RuntimeError("successful target receipt requires active-release reconciliation")
    if rid in rows and rows[rid]["state"]=="uncertain":
        raise RuntimeError("uncertain deployment cannot be replayed")
    return rid, int(rid not in rows)

print(*select(rows,target,retry))
PYRETRY
)
read -r rid needs_stage <<< "$selection"
[[ "$rid" =~ ^[a-f0-9]{32}$ && "$needs_stage" =~ ^[01]$ ]] || exit 2
if [[ "$needs_stage" == 1 ]]; then
sudo -n /bin/bash -s -- "$gway" "$target" "$retry" <<'ROOT'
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
if [[ -n "$3" ]]; then
    stage+=(--retry-failed-request "$3")
fi
"${stage[@]}"
"${stage[@]}" --apply
ROOT
fi
flock -u 9
exec 9>&-
# The local owner uses the same durable node-owned broker as MCP, with a
# stable request ID per target SHA or explicitly authorized predecessor.
# Existing attempts are observed, never re-launched.
python3 -I -B - "$target" "$rid" "$needs_stage" <<'PY'
import hashlib, json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
from gway_remote.mcp_deployment_broker import accept, request_status, preview
target,rid,needs_stage=sys.argv[1:]
assert preview("arthexis")["revision"] == target
row=(accept("arthexis",rid,expected_revision=target) if needs_stage=="1"
     else request_status("arthexis",rid))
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
sudo -n test ! -L /opt/arthexis/.activation-pending
curl --noproxy '*' --max-time 5 -fsS -H 'Host: arthexis.com' http://127.0.0.1:8888/health/
[[ "$(fingerprint)" == "$before" ]] || { echo "OCPP service baseline changed" >&2; exit 5; }
echo "ARTHEXIS_MAIN_DEPLOYMENT_ACCEPTED $target"
