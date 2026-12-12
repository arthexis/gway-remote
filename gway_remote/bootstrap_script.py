"""Pure renderer of the HTTPS bootstrap shell artifact.

Keep this separate from HTTP transport and the enrollment ledger. The
standalone client is still served unchanged and must not import the package.
Render is pure: it does not install, enroll, connect or reveal a token in logs.
"""
from __future__ import annotations


def render_bootstrap_script(secret: str, device: str, server_key: str,
                            *, repair_host_identity: bool = False, satellite_plan=None, session_id=None) -> bytes:
    """Return the established stage-one shell bytes, without side effects."""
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
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 curl wireguard-tools
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT HUP INT TERM
curl -fsS --proto '=https' --max-redirs 0 'https://register.gelectriic.com/v1/bootstrap/{secret}/client.py' -o "$temp/client.py"
printf '%s' '{secret}' > "$temp/session"
python3 "$temp/client.py" bootstrap --device '{device}' --server-public-key '{server_key}' --token-file "$temp/session"{' --repair' if repair_host_identity else ''} "$@"
pub="$(wg show gway public-key)"
printf '{{"device":"%s","public_key":"%s"}}' '{device}' "$pub" > "$temp/ack.json"
curl -fsS --proto '=https' --max-redirs 0 -X POST -H 'Content-Type: application/json' --data-binary @"$temp/ack.json" 'https://register.gelectriic.com/v1/bootstrap/{secret}/complete' >/dev/null
"""
    if satellite_plan is not None:
        import base64
        import re
        from pathlib import Path
        from .satellite_plan import validate_plan
        plan = validate_plan(device, satellite_plan)
        if repair_host_identity or not isinstance(session_id,str) or not re.fullmatch("[a-f0-9]{32}", session_id):
            raise ValueError("invalid satellite session")
        runner = Path(__file__).with_name("satellite_provision.py").read_bytes()
        # No shell interpolation of the approved JSON or Python artifact.
        payload = base64.b64encode(plan.encode()).decode("ascii")
        code = base64.b64encode(runner).decode("ascii")
        guard = (
            'test "$#" -eq 0 && test -n "${SUDO_USER:-}" && test "$SUDO_USER" != root '
            '|| { echo "satellite requires local non-root sudo origin" >&2; exit 1; }\n'
            'test -r /sys/class/net/eth0/carrier && test "$(cat /sys/class/net/eth0/carrier)" = 0 '
            '|| { echo "disconnect charger before bootstrap" >&2; exit 1; }\n'
        )
        source = source.replace("command -v apt-get", guard + "command -v apt-get", 1)
        source = source.replace("python3 curl wireguard-tools", "python3 curl wireguard-tools git ansible-core openssh-server", 1)
        payload_stage = (
            f"printf '%s' '{payload}' | base64 -d > \"$temp/plan.json\"\n"
            f"printf '%s' '{code}' | base64 -d > \"$temp/runner.py\"\n"
            'python3 "$temp/runner.py" precheck "$SUDO_USER"\n'
        )
        source = source.replace('curl -fsS --proto', payload_stage + 'curl -fsS --proto', 1)
        prepare = f"python3 \"$temp/runner.py\" prepare \"$temp/plan.json\" '{session_id}' \"$SUDO_USER\"\n"
        source = source.replace('pub="$(wg show gway public-key)"', prepare + 'pub="$(wg show gway public-key)"', 1)
        source += 'rm -rf "$temp"\npython3 /var/lib/gway-satellite-bootstrap/runner.py ack\npython3 /var/lib/gway-satellite-bootstrap/runner.py resume\n'
    return source.encode("utf-8")
