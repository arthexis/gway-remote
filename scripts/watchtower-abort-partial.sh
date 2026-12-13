#!/bin/sh
# Explicit owner recovery using the existing Watchtower administrative SSH
# and sudo path. Never runs a deployment, issues a grant, or accepts a command.
set -eu
umask 077
[ "$#" -eq 3 ] || exit 2
reviewed=$1
target=$2
token=$3
for sha in "$reviewed" "$target"; do
    case "$sha" in *[!0-9a-f]*|'') exit 2;; esac
    [ "${#sha}" -eq 40 ] || exit 2
done
case "$token" in *[!0-9a-f]*|'') exit 2;; esac
[ "${#token}" -eq 32 ] || exit 2
[ "$(id -un)" = ubuntu ] && [ "$(id -u)" -ne 0 ] || exit 2
state="$HOME/.local/state/gway-remote"
[ -d "$state" ] && [ ! -L "$HOME/.local" ] && [ ! -L "$HOME/.local/state" ] && [ ! -L "$state" ] || exit 2
[ -f "$state/deploy.lock" ] && [ ! -L "$state/deploy.lock" ] || exit 2
exec 9<>"$state/deploy.lock"
flock -n 9 || { echo "Watchtower deployment already running" >&2; exit 3; }
tmp=$(mktemp -d "$state/watchtower-recovery.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT HUP INT TERM
git clone --quiet --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$tmp/source"
[ "$(git -C "$tmp/source" rev-parse HEAD)" = "$reviewed" ] || exit 3
git -C "$tmp/source" checkout --quiet --detach "$reviewed"
[ -z "$(git -C "$tmp/source" status --porcelain)" ] || exit 3
health() {
    systemctl is-active --quiet gway-mcp-gateway.service
    systemctl is-active --quiet gway-mcp-link.service
    /usr/bin/python3 -I - <<'PY'
import json
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler
opener = build_opener(ProxyHandler({}))
try:
    opener.open("http://127.0.0.1:19010/mcp", timeout=8)
except HTTPError as exc:
    if exc.code != 405:
        raise SystemExit("gateway health failed") from None
else:
    raise SystemExit("gateway health failed")
with opener.open("http://127.0.0.1:19012/.well-known/oauth-authorization-server", timeout=8) as response:
    data = json.loads(response.read(65537))
    if (response.status != 200 or data.get("issuer") != "https://remote.arthexis.com"
            or data.get("authorization_response_iss_parameter_supported") is not True
            or "S256" not in data.get("code_challenge_methods_supported", [])):
        raise SystemExit("OAuth health failed")
PY
}
health
# The existing root-owned journal binds the previous revision, manifests,
# units and ownership. abort-partial refuses all other phases or owners.
sudo -n /usr/bin/python3 -I "$tmp/source/scripts/stage-mcp-runtime.py" --operation abort-partial --revision "$target" --token "$token" --verified
health
printf '%s\n' 'watchtower_partial_recovery=verified'
