"""Pure renderer of the HTTPS bootstrap shell artifact.

Keep this separate from HTTP transport and the enrollment ledger. The
standalone client is still served unchanged and must not import the package.
Render is pure: it does not install, enroll, connect or reveal a token in logs.
"""
from __future__ import annotations

import shlex

# Immutable reviewed composition from #1055. A different recipe needs a
# new profile version rather than silently changing an issued session.
SATELLITE_PROFILE = "ocpp-satellite-v1"
SATELLITE_REMOTE = "d65a963865fb605e19a8777b5fd39225ebe8344c"
SATELLITE_CSMS = "ed787d8908a3cb4c95e514aa974fecb3999dba4d"
SATELLITE_REPORTS = "5bf43f8a15517a84cbf22c6f3d39bbfc0fc69152"


def satellite_install_script() -> str:
    """Run the existing composition as the selected non-root operator."""
    return f'''set -eu
umask 077
unset SUDO_USER SUDO_UID SUDO_GID SUDO_COMMAND
[ "$(id -u)" != 0 ] && [ "$(hostname -s)" = gway-003 ] || exit 1
# Respect normal local sudo policy; never install a new sudoers rule.
if ! sudo -n true 2>/dev/null; then sudo -v </dev/tty; fi
sudo -n true
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
checkout() {{
    git init -q "$work/$1"
    git -C "$work/$1" remote add origin "https://github.com/arthexis/$1.git"
    git -C "$work/$1" -c http.sslVerify=true fetch --no-tags --depth=1 origin "$2"
    git -C "$work/$1" checkout -q --detach FETCH_HEAD
    [ "$(git -C "$work/$1" rev-parse HEAD)" = "$2" ]
}}
checkout gway-remote {SATELLITE_REMOTE}
checkout ocpp-csms {SATELLITE_CSMS}
checkout ocpp-reports {SATELLITE_REPORTS}
cd "$work/gway-remote"
ansible-playbook -i ansible/inventory/satellite-staging.yml ansible/playbooks/provision-satellite.yml --limit gway-003 -e satellite_action=apply -e satellite_console_approved=true -e satellite_remote_revision={SATELLITE_REMOTE} -e "satellite_csms_checkout=$work/ocpp-csms" -e "satellite_reports_checkout=$work/ocpp-reports"
'''



def render_bootstrap_script(secret: str, device: str, server_key: str,
                            *, repair_host_identity: bool = False,
                            profile: str | None = None) -> bytes:
    """Return the established stage-one shell bytes, without side effects."""
    if profile is not None and (profile != SATELLITE_PROFILE or device != "gway-003"
                                or repair_host_identity):
        raise ValueError("unsupported bootstrap profile")
    profile_preflight = ""
    profile_install = ""
    ack_profile = ""
    if profile:
        profile_preflight = """[ "$(uname -m)" = aarch64 ] && [ -e /sys/class/net/eth0 ] || { echo 'unsupported satellite hardware' >&2; exit 1; }
"""
        # The selected executor policy was persisted by the standalone client.
        operator_read = 'import runpy,sys; print(runpy.run_path(sys.argv[1])["read_executor_policy"]())'
        profile_install = ('operator="$(python3 -c ' + shlex.quote(operator_read)
                           + ' "$temp/client.py")"\n'
                           + 'runuser -u "$operator" -- /bin/sh -c '
                           + shlex.quote(satellite_install_script()) + "\n")
        ack_profile = ',"profile":"ocpp-satellite-v1"'
    source = f"""#!/bin/sh
set -eu
umask 077
if [ "$(id -u)" != 0 ]; then echo 'bootstrap requires root' >&2; exit 1; fi
# Never bootstrap the Watchtower enrollment owner as a satellite.
if [ -e /etc/gway-remote/watchtower.json ] || [ -e /etc/systemd/system/gway-remote-watchtower.service ]; then
  echo 'refusing satellite bootstrap on Watchtower' >&2
  exit 1
fi
# A copied bearer must not silently enroll the wrong node.
if [ "$(hostname -s)" != '{device}' ]; then
  echo 'satellite bootstrap target hostname mismatch' >&2
  exit 1
fi
# An override is accepted only as an explicit provisioning argument.
if [ "$#" -ne 0 ] && {{ [ "$#" -ne 2 ] || [ "$1" != "--executor-user" ]; }}; then
  echo 'usage: bootstrap [--executor-user EXISTING_NON_ROOT_ACCOUNT]' >&2
  exit 2
fi
# Host-identity repair is identity-neutral: keep root-only repair supported.
if [ "{'1' if repair_host_identity else '0'}" = "1" ] && [ "$#" -ne 0 ]; then
  echo 'host identity repair does not accept executor override' >&2
  exit 2
fi
if [ "$#" -eq 0 ] && [ -z "${{SUDO_USER:-}}" ] && [ "{'1' if repair_host_identity else '0'}" != "1" ]; then
  echo 'bootstrap requires sudo origin or --executor-user' >&2
  exit 2
fi
command -v apt-get >/dev/null || {{ echo 'unsupported distribution' >&2; exit 1; }}
{profile_preflight}export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 curl wireguard-tools{' git ansible-core python3-venv openssh-server' if profile else ''}
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT HUP INT TERM
curl -fsS --proto '=https' --max-redirs 0 'https://register.gelectriic.com/v1/bootstrap/{secret}/client.py' -o "$temp/client.py"
printf '%s' '{secret}' > "$temp/session"
python3 "$temp/client.py" bootstrap --device '{device}' --server-public-key '{server_key}' --token-file "$temp/session"{' --repair' if repair_host_identity else ''} "$@"
{profile_install}pub="$(wg show gway public-key)"
printf '{{"device":"%s","public_key":"%s"{ack_profile}}}' '{device}' "$pub" > "$temp/ack.json"
curl -fsS --proto '=https' --max-redirs 0 -X POST -H 'Content-Type: application/json' --data-binary @"$temp/ack.json" 'https://register.gelectriic.com/v1/bootstrap/{secret}/complete' >/dev/null
"""
    return source.encode("utf-8")
