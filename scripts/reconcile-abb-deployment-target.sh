#!/bin/bash
# Existing owner-approved bastion only; deploy eligibility, never either product.
set -euo pipefail
[[ $# == 4 && $(hostname -s) == gway-001 ]] || exit 2
mode=$1; gway=$2; arthexis=$3; reports=$4
case "$mode" in plan|apply|receiver-plan|receiver-apply) ;; *) exit 2 ;; esac
for sha in "$gway" "$arthexis" "$reports"; do [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2; done
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 ocpp-abb-1 "bash -s -- '$mode' '$gway' '$arthexis' '$reports'" <<'ABB'
set -euo pipefail
[[ $(hostname -s) == ocpp-abb-1 && $(id -un) == ubuntu ]] || exit 2
if [[ "$1" == apply || "$1" == receiver-apply ]]; then
  state="$HOME/.local/state"
  [[ -d "$state" && ! -L "$state" && ! -L "$state/ocpp-abb-1-deploy.lock" ]] || exit 2
  umask 077
  exec 9>>"$state/ocpp-abb-1-deploy.lock"
  flock -n 9 || { echo "Existing ABB deployment busy" >&2; exit 3; }
fi
sudo -n /bin/bash -s -- "$@" <<'ROOT'
set -euo pipefail
umask 077
[[ $(id -u) == 0 && $(hostname -s) == ocpp-abb-1 && $# == 4 ]] || exit 2
mode=$1; gway=$2; arthexis=$3; reports=$4
case "$mode" in plan|apply|receiver-plan|receiver-apply) ;; *) exit 2 ;; esac
for sha in "$gway" "$arthexis" "$reports"; do [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2; done
source=$(mktemp -d /root/gway-abb-eligibility.XXXXXXXX)
trap 'rm -rf -- "$source"' EXIT
GIT_TERMINAL_PROMPT=0 git clone --quiet --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$source"
[[ $(git -C "$source" rev-parse HEAD) == "$gway" ]] || exit 4
python3 -B "$source/scripts/verify-exec-relay-policy.py" --user ubuntu
stage=(python3 -B "$source/scripts/stage-abb-deployments.py" --expected-gway-revision "$gway" --arthexis-revision "$arthexis" --reports-revision "$reports")
if [[ "$mode" == receiver-* ]]; then
  # Validate both installed declarations without refreshing either one.
  python3 -B - "$arthexis" "$reports" <<'PINS'
import json, sys
from pathlib import Path
p = Path("/etc/gway-remote/abb-deployments.json")
expected = {"schema": 1, "applications": {"arthexis": sys.argv[1], "ocpp_reports": sys.argv[2]}}
assert json.loads(p.read_text()) == expected, "existing application pins changed"
PINS
  # Verify both actual recipes, then dry-run eligibility for current main.
  # The receiver-only path never applies the dry-run pins.
  python3 -I -B - "$source" "$arthexis" "$reports" <<'RESOLVE'
import sys
sys.path.insert(0, sys.argv[1])
from gway_remote.abb_deployment_policy import resolve
assert resolve("arthexis")["revision"] == sys.argv[2]
assert resolve("ocpp_reports")["revision"] == sys.argv[3]
RESOLVE
  candidate=$(git ls-remote --exit-code https://github.com/arthexis/arthexis.git refs/heads/main | cut -f1)
  [[ "$candidate" =~ ^[a-f0-9]{40}$ ]] || exit 4
  stage=(python3 -B "$source/scripts/stage-abb-deployments.py" --expected-gway-revision "$gway" --arthexis-revision "$candidate" --reports-revision "$reports")
  stage+=(--preserve-reports)
fi
"${stage[@]}"
[[ "$mode" == apply || "$mode" == receiver-apply ]] || exit 0
fingerprint() {
  for svc in ocpp-csms ocpp-csms-diagnose ocpp-reports-collector ocpp-reports-csms-reader ocpp-reports-ingest ocpp-reports-dashboard ocpp-reports-dashboard-admin ocpp-reports-dashboard-audi ocpp-reports-lcd-hook nginx; do
    systemctl is-active --quiet "$svc.service" || return 1
    systemctl show "$svc.service" -p Id -p MainPID -p ExecMainStartTimestampMonotonic
  done
  readlink -f /opt/ocpp-reports/current
}
before=$(fingerprint)
if [[ "$mode" == receiver-apply ]]; then
  pins_before=$(sha256sum /etc/gway-remote/abb-deployments.json)
fi
# Canonical installer owns the durable admission gate, drain and package switch.
# Never invoke from an ABB node_exec job: that job would be in its own drain.
python3 -B "$source/scripts/install-package-archive.py" --source "$source" --root /opt/gway-remote --guard-executor
python3 -B "$source/scripts/verify-exec-relay-policy.py" --user ubuntu
[[ $(fingerprint) == "$before" ]] || { echo "Existing OCPP services changed; eligibility not published" >&2; exit 5; }
if [[ "$mode" == receiver-apply ]]; then
  [[ $(sha256sum /etc/gway-remote/abb-deployments.json) == "$pins_before" ]] || exit 5
  echo ABB_RECEIVER_UPDATED_NO_APPLICATION_DECLARATION_CHANGE
  exit 0
fi
"${stage[@]}" --apply
[[ $(fingerprint) == "$before" ]] || { echo "OCPP fingerprint changed during eligibility publication" >&2; exit 5; }
echo ABB_ELIGIBILITY_STAGED_NO_APPLICATION_DEPLOYMENT
ROOT
ABB
