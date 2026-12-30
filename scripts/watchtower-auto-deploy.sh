#!/bin/sh
# D1: Execute ONLY the existing Watchtower MCP Ansible play from a reviewed
# main revision on the dedicated Watchtower runner. Never edits an operator's
# existing Git checkout.
set -eu
umask 077

sha=${1:-}
case "$sha" in
  *[!0-9a-f]*|'') echo "Invalid reviewed revision" >&2; exit 2 ;;
esac
[ "${#sha}" -eq 40 ] || { echo "Reviewed revision must be a full SHA" >&2; exit 2; }
[ "$#" -eq 1 ] || exit 2
[ "$(id -un)" = ubuntu ] || { echo "Unexpected Watchtower operator" >&2; exit 2; }
[ "$(id -u)" -ne 0 ] || { echo "Root deployment caller denied" >&2; exit 2; }

# Fail closed on hosts that were never explicitly provisioned. Do not install
# credentials, create OAuth services or enable any existing disabled service.
[ -f /etc/gway-mcp-gateway/link.env ] || { echo "Watchtower OAuth not provisioned" >&2; exit 2; }
[ -f /etc/systemd/system/gway-mcp-link.service ] || exit 2
[ -L /opt/gway-mcp/current ] || exit 2
systemctl is-enabled --quiet gway-mcp-link.service || exit 2
systemctl is-enabled --quiet gway-mcp-gateway.service || exit 2
sudo -n true || { echo "Unattended existing Ansible sudo unavailable" >&2; exit 2; }
command -v ansible-playbook >/dev/null
command -v git >/dev/null
command -v flock >/dev/null

# Load the reviewed sibling helper from this runner's pinned checkout.
. "$(dirname -- "$0")/operator-deploy-lock.sh"
operator_deploy_lock_acquire
state="$state_dir"

tmp=$(mktemp -d "$state/watchtower-auto.XXXXXXXX")
# One identity per deployment attempt, including repeated deployments of a SHA.
notice_id=
notice_ready=false
watchtower_notice() {
  [ "$notice_ready" = true ] || return 0
  GWAY_DEPLOY_LCD_NOTIFICATIONS=1 PYTHONPATH="$tmp/source" /usr/bin/python3 -c '
import sys
from gway_remote.deployment_sound import DeploymentSound
DeploymentSound("gway-remote", sys.argv[1], revision=sys.argv[2],
                node="watchtower", origin_node="gelectriic.com")(sys.argv[3])
' "$notice_id" "$sha" "$1" >/dev/null 2>&1 || :
}
watchtower_cleanup() {
  result=$?
  trap - EXIT HUP INT TERM
  if [ "$result" -ne 0 ]; then watchtower_notice deploy-failed; fi
  rm -rf -- "$tmp"
  exit "$result"
}
trap watchtower_cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# The protected workflow already delivered the exact reviewed checkout.
# Copy locally to the disposable transaction tree; do not query mutable main.
runner_source="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
[ "${GITHUB_ACTIONS:-}" = true ] &&
  [ "${GITHUB_REPOSITORY:-}" = arthexis/gway-remote ] &&
  [ "${GITHUB_REF:-}" = refs/heads/main ] &&
  [ "${GITHUB_SHA:-}" = "$sha" ] || exit 2
case "$(git -C "$runner_source" remote get-url origin)" in
  https://github.com/arthexis/gway-remote|https://github.com/arthexis/gway-remote.git) ;;
  *) echo "Unexpected reviewed checkout origin" >&2; exit 3 ;;
esac
[ "$(git -C "$runner_source" rev-parse --verify HEAD)" = "$sha" ] || exit 3
[ -z "$(git -C "$runner_source" status --porcelain --untracked-files=all)" ] || exit 3
git clone --quiet --no-local --no-checkout -- "$runner_source" "$tmp/source"
git -C "$tmp/source" checkout --quiet --detach "$sha"
observed=$(git -C "$tmp/source" rev-parse --verify HEAD)
[ "$observed" = "$sha" ] || exit 3
# Recheck the admitted local baseline under the ordinary deployment lock.
if [ "${GWAY_DEPLOY_PARALLEL:-false}" = true ]; then
  baseline=$(readlink /opt/gway-mcp/current)
  [ "$baseline" = "releases/${PUSH_BEFORE:?missing admitted baseline}" ] ||
    [ "$baseline" = "releases/$sha" ] || {
      echo "Watchtower baseline changed after admission" >&2; exit 3;
    }
fi
[ -z "$(git -C "$tmp/source" status --porcelain)" ] || exit 3

# Reject stale attempts before changing even the installed supervisor.
# Its child repeats the check after the descriptor handoff.
/usr/bin/python3 -IB "$tmp/source/scripts/backend_publication.py" watchtower "$sha"

# Check the reviewed enrollment schema before any release activation. This
# tag runs only the read-only maintenance prerequisites and schema check.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-enrollment-refresh.yml" \
  --tags enrollment_schema_preflight

# Opt in only when the private source route is provisioned.
if [ -f "$HOME/.config/gway-lcd-sound/server-source.json" ] &&
   [ -f "$HOME/.config/gway-lcd-sound/server-source.token" ] &&
   notice_id=$(/usr/bin/python3 -c 'import uuid; print(uuid.uuid4().hex)' 2>/dev/null) &&
   [ -n "$notice_id" ]; then
  notice_ready=true
fi
watchtower_notice deploy-started

# Reuse the operator handoff in this shell so it can release and reacquire
# fd 9 around the local transaction. Unfinished journals require recovery.
. "$tmp/source/scripts/watchtower-mcp-transaction.sh"
watchtower_mcp_transaction "$tmp/source" "$sha"
# Read the sealed release as the operator. Never import from the runtime.
watchtower_release_digest() {
  /usr/bin/python3 -I -B - "$tmp/source/scripts/stage-mcp-runtime.py" "$sha" <<'PY'
from pathlib import Path
import runpy
import sys

check = runpy.run_path(sys.argv[1])["watchtower_release_digest"]
try:
    print(check(Path("/opt/gway-mcp"), sys.argv[2]))
except (OSError, ValueError, RuntimeError, KeyError):
    raise SystemExit("Watchtower release integrity check failed") from None
PY
}
initial_digest=$(watchtower_release_digest)
watchtower_notice deploy-activated

# Enrollment is a distinct pre-provisioned Watchtower-only service. Refresh it
# from the same reviewed SHA; never run this play on a satellite or gway-001.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-enrollment-refresh.yml"

# The existing GWay mobile API is already reachable over WireGuard.
# Activate only its reviewed, bounded GET-only PDF location on an already
# provisioned TLS vhost; rollback preserves the old snippet on failure.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-odoo-pdf-route.yml"

# Dedicated bounded Feed activation (no credential issuance).
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-activity-feed.yml"

# Same rollback-managed HTTPS snippet; only exact mobile read route.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-mobile-feed-route.yml"

# Existing owner-approved Android App Links on the same TLS gateway, with
# independent rollback. No changes to charger access or OAuth credentials.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-android-oauth.yml"

# Verify the existing pinned ABB receiver admits only CSMS reads before
# enabling the one-node gateway flag. Never change the existing relay grant.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-abb-csms-read.yml"

actual=$(readlink /opt/gway-mcp/current)
[ "$actual" = "releases/$sha" ] || {
  echo "Watchtower current release does not match requested SHA" >&2; exit 1;
}
systemctl is-active --quiet gway-mcp-link.service
systemctl is-active --quiet gway-mcp-gateway.service
# A public OAuth discovery URL is deliberately not involved in this check.
python3 - <<'PY'
import json
from urllib.request import urlopen
with urlopen("http://127.0.0.1:19012/.well-known/oauth-authorization-server",
             timeout=8) as response:
    result = json.load(response)
assert result["issuer"] == "https://remote.arthexis.com"
assert "S256" in result["code_challenge_methods_supported"]
PY
final_digest=$(watchtower_release_digest)
[ -n "$initial_digest" ] && [ "$final_digest" = "$initial_digest" ] || {
  echo "Watchtower manifest changed during follow-on deployment" >&2; exit 1;
}
printf 'watchtower_manifest_verified=%s\n' "$sha"
watchtower_notice deploy-verified
printf 'watchtower_mcp_revision=%s\n' "$sha"
