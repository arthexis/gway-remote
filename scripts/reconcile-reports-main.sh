#!/bin/bash
# Trusted owner-dispatched Reports admission workflow only; executed on ABB.
set -euo pipefail
[[ $# == 2 && $(hostname -s) == ocpp-abb-1 && $(id -un) == ubuntu && "$HOME" == /home/ubuntu ]] || exit 2
gway=$1; target=$2
for sha in "$gway" "$target"; do [[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2; done
here="$(cd "$(dirname "$0")" && pwd -P)"
[[ "$(git -C "$here/.." rev-parse HEAD)" == "$gway" ]] || exit 4
[[ "$(git ls-remote https://github.com/arthexis/ocpp-reports.git refs/heads/main | cut -f1)" == "$target" ]] || exit 4
[[ "$(cat /opt/ocpp-reports/role)" == watchtower ]] || exit 2

health() {
  for svc in ocpp-csms ocpp-reports-collector ocpp-reports-csms-reader ocpp-reports-ingest ocpp-reports-dashboard ocpp-reports-dashboard-admin ocpp-reports-dashboard-audi; do
    systemctl is-active --quiet "$svc.service" || return 1
  done
}
health
csms_before=$(systemctl show ocpp-csms.service -p MainPID -p ExecMainStartTimestampMonotonic)
active=$(readlink -f /opt/ocpp-reports/current)
[[ "$active" =~ ^/opt/ocpp-reports/releases/[a-f0-9]{40}-pkg$ ]] || exit 4
active_sha=${active##*/}; active_sha=${active_sha%-pkg}
umask 077
state="$HOME/.local/state"
[[ -d "$state" && ! -L "$state" && ! -L "$state/ocpp-abb-1-deploy.lock" ]] || exit 2
exec 9>>"$state/ocpp-abb-1-deploy.lock"
flock -n 9 || { echo "Existing ABB deployment busy" >&2; exit 3; }
# Check durable receipt ownership and outstanding requests before changing the pin.
selection=$(python3 -I -B "$here/abb-reports-request.py" select "$target" "$active_sha")
read -r rid action <<< "$selection"
[[ "$rid" =~ ^[a-f0-9]{32}$ && "$action" =~ ^(stage|observe|reconcile)$ ]] || exit 2
if [[ "$action" == stage || "$action" == reconcile ]]; then
  sudo -n /bin/bash -s -- "$gway" "$target" <<'ROOT'
set -euo pipefail
umask 077
src=$(mktemp -d /root/abb-reports-stage.XXXXXXXX)
trap 'rm -rf -- "$src"' EXIT
GIT_TERMINAL_PROMPT=0 git clone -q --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$src"
[[ "$(git -C "$src" rev-parse HEAD)" == "$1" ]] || exit 4
arthexis=$(python3 -c 'import json; print(json.load(open("/etc/gway-remote/abb-deployments.json"))["applications"]["arthexis"])')
[[ "$arthexis" =~ ^[a-f0-9]{40}$ ]] || exit 4
python3 -B "$src/scripts/verify-exec-relay-policy.py" --user ubuntu
stage=(python3 -B "$src/scripts/stage-abb-deployments.py" --expected-gway-revision "$1" --arthexis-revision "$arthexis" --reports-revision "$2" --preserve-arthexis)
"${stage[@]}"
"${stage[@]}" --apply
ROOT
fi
# The managed broker's recipe takes this same application deployment lock.
flock -u 9
exec 9>&-
[[ "$(git ls-remote https://github.com/arthexis/ocpp-reports.git refs/heads/main | cut -f1)" == "$target" ]] || exit 4
if [[ "$action" == reconcile ]]; then
  python3 -I -B "$here/abb-reports-request.py" verify-pin "$target"
else
  python3 -I -B "$here/abb-reports-request.py" run "$target" "$rid" "$action"
fi
[[ "$(readlink -f /opt/ocpp-reports/current)" == "/opt/ocpp-reports/releases/$target-pkg" ]] || exit 4
health
[[ "$(systemctl show ocpp-csms.service -p MainPID -p ExecMainStartTimestampMonotonic)" == "$csms_before" ]] || exit 5
echo "REPORTS_MAIN_DEPLOYMENT_ACCEPTED $target"
