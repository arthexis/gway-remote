#!/bin/sh
# D1: Execute ONLY the existing Watchtower MCP Ansible play from a reviewed
# main revision. Intended as stdin to the already trusted gway-001 -> Watchtower
# operator SSH connection. Never edits an operator's existing Git checkout.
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

# An interrupted physical-slot transaction must use the
# independent maintenance playbook, not a legacy pointer update.
for slot_root in /opt/gway-mcp; do
  for slot_marker in .slot-maintenance.json .slot-adoption.json .slot-transition.json .slot-control .slot-build .slot-staging .slot-bootstrap.json .slot-start-blocked .slot-verify-blocked; do
    if [ -e "$slot_root/$slot_marker" ] || [ -L "$slot_root/$slot_marker" ]; then
      echo "Physical-slot maintenance required: $slot_root" >&2
      exit 3
    fi
  done
done

# Fail closed on hosts that were never explicitly provisioned. Do not install
# credentials, create OAuth services or enable any existing disabled service.
[ -f /etc/gway-mcp-gateway/link.env ] || { echo "Watchtower OAuth not provisioned" >&2; exit 2; }
[ -f /etc/systemd/system/gway-mcp-link.service ] || exit 2
{ [ -L /opt/gway-mcp/current ] || [ -f /opt/gway-mcp/current/.slot-manifest.json ]; } || exit 2
[ ! -e /opt/gway-mcp/.runtime-transition.json ] &&
[ ! -L /opt/gway-mcp/.runtime-transition.json ] || {
  echo "Unfinished Watchtower runtime transition; explicit recovery required" >&2; exit 3;
}
systemctl is-enabled --quiet gway-mcp-link.service || exit 2
systemctl is-enabled --quiet gway-mcp-gateway.service || exit 2
sudo -n true || { echo "Unattended existing Ansible sudo unavailable" >&2; exit 2; }
command -v ansible-playbook >/dev/null
command -v git >/dev/null
command -v flock >/dev/null

state="$HOME/.local/state/gway-remote"
[ ! -L "$HOME/.local" ] && [ ! -L "$HOME/.local/state" ] && [ ! -L "$state" ] || {
  echo "Unsafe deployment state path" >&2; exit 2;
}
mkdir -p "$state"
[ ! -L "$state/deploy.lock" ] || { echo "Unsafe deployment lock" >&2; exit 2; }
: >> "$state/deploy.lock"
exec 9<>"$state/deploy.lock"
# Share the same lock used by the existing operator deploy.sh.
flock -n 9 || { echo "Watchtower deployment already running" >&2; exit 3; }

tmp=$(mktemp -d "$state/watchtower-auto.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT HUP INT TERM

# A disposable, pinned checkout avoids modifying a dirty operator checkout.
# This is the reviewed public/private repo URL already used by the operator.
git clone --quiet --depth 1 --single-branch --branch main \
  https://github.com/arthexis/gway-remote.git "$tmp/source"
observed=$(git -C "$tmp/source" rev-parse --verify HEAD)
[ "$observed" = "$sha" ] || {
  echo "Main advanced or does not match reviewed SHA; refusing deployment" >&2
  exit 3
}
git -C "$tmp/source" checkout --quiet --detach "$sha"
[ -z "$(git -C "$tmp/source" status --porcelain)" ] || exit 3

# This existing playbook performs staged activation, checks the OAuth/gateway
# services and restores the previous release pointer/units on failure.
ansible-playbook -i localhost, -c local \
  "$tmp/source/ansible/playbooks/watchtower-mcp.yml"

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

if [ -f /opt/gway-mcp/current/.slot-manifest.json ] && [ ! -L /opt/gway-mcp/current ]; then
  actual=$(python3 -c 'import json; print("releases/"+json.load(open("/opt/gway-mcp/current/.slot-manifest.json"))["revision"])')
else
  actual=$(readlink /opt/gway-mcp/current)
fi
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
printf 'watchtower_mcp_revision=%s\n' "$sha"
