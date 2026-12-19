#!/bin/sh
# Local managed bootstrap only. No enrollment or central authorization.
set -eu
if [ "$#" -ne 3 ]; then
    echo 'Usage: sh scripts/provision-remote-only.sh NODE REVISION RELAY_PUBLIC_KEY' >&2
    exit 2
fi
node=$1
revision=$2
relay=$3
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
[ "$(id -u)" != 0 ] || exit 2
printf '%s\n' "$node" | grep -Eq '^gway-[0-9]+$' || exit 2
[ "$node" != gway-001 ] && [ "$(hostname -s)" = "$node" ] || exit 2
[ ! -e /etc/gway-remote/watchtower.json ] &&
    [ ! -e /etc/systemd/system/gway-remote-watchtower.service ] || exit 2
printf '%s\n' "$revision" | grep -Eq '^[0-9a-f]{40}$' || exit 2
[ "$(git -C "$root" rev-parse --verify HEAD)" = "$revision" ] || exit 2
[ -z "$(git -C "$root" status --porcelain --untracked-files=all)" ] || exit 2
[ "$(uname -s)" = Linux ] && command -v apt-get >/dev/null || exit 2
case "$(uname -m)" in aarch64|x86_64) ;; *) exit 2;; esac
operator=$(python3 -B -c 'import runpy,sys; print(runpy.run_path(sys.argv[1])["read_executor_policy"]())' "$root/gway_remote/wireguard_satellite.py")
[ "$operator" = "$(id -un)" ] || exit 2
sudo -n true
vars=$(python3 -c 'import json,re,sys; key=sys.argv[1]; assert re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [A-Za-z0-9_.@-]+)?",key); print(json.dumps(dict(gway_remote_minimal_bootstrap=True,gway_exec_transport_prepare=True,gway_exec_relay_public_key=key)))' "$relay")
export GWAY_REMOTE_SKIP_MCP=1 PYTHONDONTWRITEBYTECODE=1
cd "$root"
# Explicit arguments bypass the ordinary same-revision fast path.
sh ./deploy.sh -e "$vars"
echo 'Local remote-only installer completed; central admission and execution remain unverified.'
