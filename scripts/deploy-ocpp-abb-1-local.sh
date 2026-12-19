#!/usr/bin/env bash
# Fixed deployment entry points executed on ABB, never on a PR or a general-purpose target.
set -euo pipefail
[[ $# -ge 2 && $# -le 3 ]] || exit 2
repo="$1"; mode="$2"; expected=${3:-}
[[ "$(hostname -s)" == "ocpp-abb-1" ]] || { echo "Wrong deployment host" >&2; exit 2; }
[[ "$(id -un)" == "ubuntu" ]] || { echo "Wrong deployment identity" >&2; exit 2; }
case "$repo" in ocpp-csms|ocpp-reports) ;; *) exit 2 ;; esac
case "$mode" in preview|deploy|csms-read-plan|csms-read-apply) ;; *) exit 2 ;; esac
if [[ "$repo:$mode" == ocpp-reports:deploy ]]; then
  [[ "$expected" =~ ^[a-f0-9]{40}$ ]] || { echo "Reports deploy requires an exact SHA" >&2; exit 2; }
else
  [[ -z "$expected" ]] || exit 2
fi
# Fixed one-time, protected registration. Never run the product installer,
# update a long-lived checkout, or send OCPP wire traffic in these modes.
if [[ "$mode" == csms-read-* ]]; then
  [[ "$repo" == ocpp-csms ]] || exit 2
  reviewed=d085c572d8d64e4927493fb999fef21b941cc7cf
  active=49c01da7e0f05bd3e017e7e1f6d726861a0e2905
  digest=5a8ce09a59457a783af9bf8a12bedf46efa8f86aa93fe74374809280fa18df81
  umask 077
  scratch="$(mktemp -d /tmp/ocpp-csms-mcp-reviewed.XXXXXXXX)"
  trap 'rm -rf -- "$scratch"' EXIT
  git -C "$scratch" init --quiet
  GIT_TERMINAL_PROMPT=0 timeout 25 git -C "$scratch" fetch --quiet --depth=1 \
    https://github.com/arthexis/ocpp-csms.git "$reviewed"
  [[ "$(git -C "$scratch" rev-parse FETCH_HEAD)" == "$reviewed" ]] || exit 4
  mkdir -p "$scratch/ansible/playbooks"
  git -C "$scratch" show FETCH_HEAD:deploy.sh > "$scratch/deploy.sh"
  git -C "$scratch" show FETCH_HEAD:ansible/playbooks/mcp-read-registration.yml \
    > "$scratch/ansible/playbooks/mcp-read-registration.yml"
  option=()
  [[ "$mode" != csms-read-apply ]] || option+=(--apply)
  printf 'target=ocpp-abb-1 registration=%s active_revision=%s\n' "$mode" "$active"
  sh "$scratch/deploy.sh" --mcp-read-only ocpp-abb-1 "$active" "$digest" "${option[@]}"
  systemctl is-active --quiet ocpp-csms.service
  printf 'csms_read_registration_completed mode=%s revision=%s\n' "$mode" "$active"
  exit 0
fi
checkout="/home/ubuntu/Repos/$repo"
[[ -d "$checkout/.git" && ! -L "$checkout" ]] || { echo "Missing trusted checkout" >&2; exit 2; }
cd "$checkout"
[[ "$(git remote get-url origin)" == "https://github.com/arthexis/$repo" ||
   "$(git remote get-url origin)" == "https://github.com/arthexis/$repo.git" ]] ||
  { echo "Unexpected Git origin" >&2; exit 2; }
[[ "$(git branch --show-current)" == "main" ]] || { echo "Checkout is not on main" >&2; exit 2; }
[[ -z "$(git status --porcelain)" ]] || { echo "Dirty checkout; refusing" >&2; exit 2; }
[[ -x ./deploy.sh ]] || { echo "Missing repository deploy.sh" >&2; exit 2; }
printf 'target=%s repo=%s mode=%s checkout_sha=%s\n' \
  "$(hostname -s)" "$repo" "$mode" "$(git rev-parse HEAD)"
if [[ "$mode" == "preview" ]]; then
  systemctl is-active ocpp-csms.service || true
  systemctl is-active ocpp-reports-collector.service || true
  systemctl is-active ocpp-reports-dashboard-admin.service || true
  exit 0
fi
# Serialize between different repositories in addition to their per-app locks.
state=/home/ubuntu/.local/state
[[ -d "$state" && ! -L "$state" && ! -L "$state/ocpp-abb-1-deploy.lock" ]] || exit 2
exec 9>>"$state/ocpp-abb-1-deploy.lock"
flock -n 9 || { echo "Another OCPP deployment is running" >&2; exit 3; }
git fetch --no-tags origin refs/heads/main
if [[ "$repo" == "ocpp-reports" ]]; then
  [[ "$(git rev-parse FETCH_HEAD)" == "$expected" ]] ||
    { echo "Reports main moved; no deployment" >&2; exit 4; }
  systemctl is-active --quiet ocpp-csms.service
  csms_before=$(systemctl show ocpp-csms.service -p MainPID -p ExecMainStartTimestampMonotonic)
fi
git merge --ff-only FETCH_HEAD
printf 'deploying_sha=%s\n' "$(git rev-parse HEAD)"
if [[ "$repo" == "ocpp-reports" ]]; then
  [[ "$(git rev-parse HEAD)" == "$expected" ]] || exit 4
  ./deploy.sh --watchtower
  systemctl is-active --quiet ocpp-csms.service
  [[ "$(systemctl show ocpp-csms.service -p MainPID -p ExecMainStartTimestampMonotonic)" == "$csms_before" ]] ||
    { echo "CSMS process changed during Reports deployment" >&2; exit 5; }
  systemctl is-active --quiet ocpp-reports-collector.service
  systemctl is-active --quiet ocpp-reports-dashboard-admin.service
  systemctl is-active --quiet ocpp-reports-ingest.service
else
  ./deploy.sh
  systemctl is-active --quiet ocpp-csms.service
fi
# The runtime release pointer, not Git HEAD alone, proves activation.
sha="$(git rev-parse HEAD)"
if [[ "$repo" == "ocpp-reports" ]]; then
  installed="$(readlink -f /opt/ocpp-reports/current)"
  [[ "$installed" == "/opt/ocpp-reports/releases/${sha}-pkg" ]] ||
    { echo "Reports active release does not match source SHA" >&2; exit 4; }
else
  installed="$(readlink -f /home/ubuntu/.local/share/ocpp-csms/current)"
  [[ "$installed" == "/home/ubuntu/.local/share/ocpp-csms/releases/${sha:0:12}" ]] ||
    { echo "CSMS active release does not match source SHA" >&2; exit 4; }
fi
printf 'deployment_completed repo=%s installed_sha=%s\n' "$repo" "$sha"
