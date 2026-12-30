"""Pure renderer of the HTTPS bootstrap shell artifact.

Keep this separate from HTTP transport and the enrollment ledger. The
standalone client is still served unchanged and must not import the package.
Render is pure: it does not install, enroll, connect or reveal a token in logs.
"""
from __future__ import annotations

import re
import shlex

from .bootstrap_profiles import BootstrapProfileUnavailable

# Immutable reviewed composition from #1055. A different recipe needs a
# new profile version rather than silently changing an issued session.
REMOTE_ONLY_PROFILE = "remote-only-v1"
PRECONNECTED_PROFILE = "remote-only-existing-v1"
REMOTE_ONLY_PROFILES = (REMOTE_ONLY_PROFILE,)
# Candidate installer commit; preserve ancestry when merging this PR.
REMOTE_ONLY_REVISION = "446965d74b76d3df5340e148e553579ad9935bee"
SATELLITE_PROFILE = "ocpp-satellite-v1"
SATELLITE_PROFILE_V2 = "ocpp-satellite-v2"
SATELLITE_PROFILE_V3 = "ocpp-satellite-v3"
SATELLITE_PROFILE_V4 = "ocpp-satellite-v4"
SATELLITE_PROFILE_V5 = "ocpp-satellite-v5"
COLLECTOR_CONTINUATION = "ocpp-satellite-collector-v1"
COLLECTOR_CONTINUATION_V2 = "ocpp-satellite-collector-v2"
SATELLITE_PROFILES = (SATELLITE_PROFILE, SATELLITE_PROFILE_V2, SATELLITE_PROFILE_V3, SATELLITE_PROFILE_V4, SATELLITE_PROFILE_V5)
COLLECTOR_CONTINUATIONS = (COLLECTOR_CONTINUATION, COLLECTOR_CONTINUATION_V2)
MANAGED_SATELLITE_PROFILES = (SATELLITE_PROFILE_V2, SATELLITE_PROFILE_V3, SATELLITE_PROFILE_V4, SATELLITE_PROFILE_V5, *COLLECTOR_CONTINUATIONS)

# Keep satellite-specific consumers distinct from remote-only.
MANAGED_PROFILES = MANAGED_SATELLITE_PROFILES
SATELLITE_REMOTE = "d65a963865fb605e19a8777b5fd39225ebe8344c"
SATELLITE_REMOTE_V2 = "bc3cd572fd3b21fca1bebf369387b47ef63a6d14"
SATELLITE_REMOTE_V3 = "ccf8882918804a183bdc4e032b8cfa8958fe2f91"
SATELLITE_REMOTE_V5 = "0f6da1916e5aada2e43573a13ae8306755e8a99d"
SATELLITE_CSMS_V5 = "507da1da1601959590bcf02c7437c775617e698d"
SATELLITE_REPORTS_V3 = "da178f27c4231d2fbc83b28bde104d707e13e9e9"
SATELLITE_CSMS = "ed787d8908a3cb4c95e514aa974fecb3999dba4d"
SATELLITE_REPORTS = "5bf43f8a15517a84cbf22c6f3d39bbfc0fc69152"


def is_remote_only_device(device: str) -> bool:
    # The canonical node installer supports numbered GWay appliances, not ABB
    # or Watchtower gateways. General named-host enrollment remains unchanged.
    return isinstance(device, str) and bool(re.fullmatch(r"gway-[0-9]{3,}", device)) and device != "gway-001"


def remote_revision(profile: str) -> str:
    if profile in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE):
        return REMOTE_ONLY_REVISION
    if profile == SATELLITE_PROFILE:
        return SATELLITE_REMOTE
    if profile == SATELLITE_PROFILE_V5:
        return SATELLITE_REMOTE_V5
    if profile in (SATELLITE_PROFILE_V3, SATELLITE_PROFILE_V4, COLLECTOR_CONTINUATION_V2):
        return SATELLITE_REMOTE_V3
    if profile in (SATELLITE_PROFILE_V2, COLLECTOR_CONTINUATION):
        return SATELLITE_REMOTE_V2
    raise ValueError("unsupported or not yet installable bootstrap profile")


def remote_only_install_script(device: str, relay_public_key: str) -> str:
    """Render only the local installer; central completion is a separate stage."""
    if not is_remote_only_device(device):
        raise ValueError("unsupported remote-only device")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [A-Za-z0-9_.@-]+)?", relay_public_key):
        raise ValueError("invalid relay public key")
    revision = remote_revision(REMOTE_ONLY_PROFILE)
    return f'''set -eu
umask 022
export PYTHONDONTWRITEBYTECODE=1
unset SUDO_USER SUDO_UID SUDO_GID SUDO_COMMAND
[ "$(id -u)" != 0 ] && [ "$(hostname -s)" = {device} ] || exit 1
if ! sudo -n true 2>/dev/null; then sudo -v </dev/tty; fi
sudo -n true
work="$1"
[ -d "$work" ] && [ "$(stat -c %u "$work")" = "$(id -u)" ] || exit 1
git init -q "$work/gway-remote"
git -C "$work/gway-remote" remote add origin https://github.com/arthexis/gway-remote.git
git -C "$work/gway-remote" -c http.sslVerify=true fetch --no-tags --depth=1 origin {revision}
git -C "$work/gway-remote" checkout -q --detach {revision}
[ "$(git -C "$work/gway-remote" rev-parse HEAD)" = {revision} ] || exit 1
cd "$work/gway-remote"
sh scripts/provision-remote-only.sh {device} {revision} {shlex.quote(relay_public_key)}
# Confirm that the active content-addressed package matches the reviewed Git archive.
package_digest=$(git archive --format=tar HEAD -- gway_remote | sha256sum | cut -d ' ' -f 1)
[ "$(readlink /opt/gway-remote/gway_remote)" = ".package-releases/$package_digest/gway_remote" ] || exit 1
'''


def render_bootstrap_script(secret: str, device: str, server_key: str,
                            *, repair_host_identity: bool = False,
                            profile: str | None = None,
                            relay_public_key: str | None = None,
                            client_sha256: str | None = None,
                            implementation: str = "python",
                            connectivity: str | None = None,
                            existing_public_key: str | None = None) -> bytes:
    """Return the reviewed shell bytes; unimplemented modes are refused."""
    preconnected = profile == PRECONNECTED_PROFILE
    if implementation != "python" or connectivity not in (None, "managed-wireguard", "existing-wireguard") or (connectivity == "existing-wireguard" and not preconnected) or (connectivity == "managed-wireguard" and preconnected):
        raise BootstrapProfileUnavailable("bootstrap implementation/connectivity not implemented")
    if preconnected and (not isinstance(existing_public_key, str) or not re.fullmatch(r"[A-Za-z0-9+/]{43}=", existing_public_key)):
        raise ValueError("verified existing tunnel required")
    if profile in (*SATELLITE_PROFILES, *COLLECTOR_CONTINUATIONS):
        raise BootstrapProfileUnavailable("historical OCPP bootstrap profile not implemented")
    remote_only = profile in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE)
    if remote_only:
        if (repair_host_identity or relay_public_key is None or not isinstance(client_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", client_sha256)):
            raise ValueError("remote-only requires fresh profile, relay key and pinned client")
        local_install = remote_only_install_script(device, relay_public_key)
    if profile is not None and not remote_only:
        raise BootstrapProfileUnavailable("bootstrap profile not implemented")
    profile_preflight = ""
    profile_install = ""
    ack_profile = ""
    continuation = False  # Preserve the existing rendered compatibility recipe.
    collector_install = ""
    if remote_only:
        profile_preflight = """case "$(uname -m)" in aarch64|x86_64) ;; *) exit 1;; esac
"""
        operator_read = 'import runpy,sys; print(runpy.run_path(sys.argv[1])["read_executor_policy"]())'
        profile_install = ('operator="$(python3 -c ' + shlex.quote(operator_read)
                           + ' "$temp/client.py")"\n'
                           + 'workspace="$(mktemp -d)"\n'
                           + 'chmod 0711 "$workspace"\n'
                           + 'install -d -m 0700 -o "$operator" "$workspace/source"\n'
                           + 'runuser -u "$operator" -- /bin/sh -c '
                           + shlex.quote(local_install)
                           + ' remote-only-install "$workspace/source"\n')
    if remote_only:
        # The existing authenticated artifact HEAD route checks live session lifetime.
        # Do not start expensive owner installers on an expired or revoked session.
        profile_install = ("curl -fsSI --proto '=https' --max-redirs 0 "
                           + "'https://register.gelectriic.com/v1/bootstrap/" + secret
                           + "/client.py' >/dev/null 2>&1 || { echo 'bootstrap session unavailable or expired' >&2; exit 1; }\n"
                           + profile_install)
    stage_one = f"""python3 "$temp/client.py" bootstrap --device '{device}' --server-public-key '{server_key}' --token-file "$temp/session"{' --repair' if repair_host_identity else ''}{' --managed-enrollment' if remote_only else ''} "$@"
"""
    dependencies = """export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 curl wireguard-tools""" + (' git ansible-core python3-venv openssh-server' if profile else '') + '\n'
    if preconnected:
        # Remote dependencies only; never install or manipulate WireGuard.
        dependencies = "export DEBIAN_FRONTEND=noninteractive\napt-get update -qq\napt-get install -y -qq python3 curl git ansible-core python3-venv openssh-server\n"
        stage_one = f"python3 \"$temp/client.py\" verify-existing --device '{device}' --expected-public-key '{existing_public_key}'\n"
        profile_preflight += f'''command -v wg >/dev/null && [ "$(wg show gway public-key)" = '{existing_public_key}' ] || {{ echo 'existing tunnel prerequisite missing' >&2; exit 1; }}\n'''
    client_check = ""
    if remote_only:
        client_check = f"""[ "$(sha256sum "$temp/client.py" | cut -d ' ' -f 1)" = "{client_sha256}" ] || exit 1
"""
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
if [ "{'1' if continuation else '0'}" = "1" ] && [ "$#" -ne 0 ]; then
  echo 'Collector continuation does not accept executor override' >&2
  exit 2
fi
if [ "$#" -eq 0 ] && [ -z "${{SUDO_USER:-}}" ] && [ "{'1' if repair_host_identity else '0'}" != "1" ]; then
  echo 'bootstrap requires sudo origin or --executor-user' >&2
  exit 2
fi
command -v apt-get >/dev/null || {{ echo 'unsupported distribution' >&2; exit 1; }}
{profile_preflight}{dependencies}temp="$(mktemp -d)"
workspace=""
cleanup() {{
  rc=$?
  trap - EXIT HUP INT TERM
  if [ -n "$workspace" ]; then
    rm -rf --one-file-system -- "$workspace" || {{ echo 'satellite workspace cleanup failed' >&2; [ "$rc" -ne 0 ] || rc=1; }}
  fi
  rm -rf -- "$temp" || {{ [ "$rc" -ne 0 ] || rc=1; }}
  exit "$rc"
}}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
curl -fsS --proto '=https' --max-redirs 0 'https://register.gelectriic.com/v1/bootstrap/{secret}/client.py' -o "$temp/client.py"
{client_check}printf '%s' '{secret}' > "$temp/session"
{stage_one}{profile_install}{collector_install}"""
    if remote_only:
        # Never acknowledge a managed profile through the legacy WireGuard ACK.
        source += (f'python3 "$temp/client.py" remote-only-complete --device {device} '
                   f'--token-file "$temp/session" --revision {remote_revision(profile)}'
                   + (' --existing-connectivity' if preconnected else '') + '\\n')
    elif profile not in MANAGED_PROFILES:
        source += f"""pub="$(wg show gway public-key)"
printf '{{"device":"%s","public_key":"%s"{ack_profile}}}' '{device}' "$pub" > "$temp/ack.json"
curl -fsS --proto '=https' --max-redirs 0 -X POST -H 'Content-Type: application/json' --data-binary @"$temp/ack.json" 'https://register.gelectriic.com/v1/bootstrap/{secret}/complete' >/dev/null
"""
    return source.encode("utf-8")
