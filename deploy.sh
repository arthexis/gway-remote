#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# Parse every argument before any host effect. Advanced inventory/transport
# or partial-task options belong to separately reviewed direct playbooks.
deploy_usage() {
  echo "Usage: ./deploy.sh [--stage-release | [--check|--syntax-check|--list-hosts|--list-tasks|--list-tags] [-e VARS] [-v]]" >&2
}
validate_extra_vars() {
  /usr/bin/python3 - "$1" <<'PYVARS'
import json, sys
allowed = {
    "gway_remote_executor_override", "gway_remote_exec_max_active",
    "gway_remote_minimal_bootstrap", "gway_exec_transport_prepare",
    "gway_exec_relay_public_key", "gway_remote_maintenance_transition",
    "gway_remote_force_cli_repair", "gway_mcp_sources",
    "nm_uplink_provision_plan", "nm_uplink", "nm_uplink_action", "nm_uplink_apply",
}
try:
    value = sys.argv[1]
    if value.lstrip().startswith("{"):
        values = json.loads(value)
    else:
        key, sep, val = value.partition("=")
        if not sep or not val or any(ch.isspace() for ch in val):
            raise ValueError("expected JSON object or single key=value")
        values = {key: val}
    if type(values) is not dict or not values or not values.keys() <= allowed:
        raise ValueError("unsupported local deployment extra variable")
except (ValueError, TypeError):
    sys.exit("Unsupported deployment extra variables; use reviewed local provisioning variables")
PYVARS
}
validate_deploy_args() {
  deploy_mode=ordinary
  if [ "${1:-}" = "--stage-release" ]; then
    [ "$#" -eq 1 ] || { deploy_usage; return 2; }
    deploy_mode=stage
    return 0
  fi
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --check|-C|--syntax-check|--list-hosts|--list-tasks|--list-tags|--help|-h|--version)
        [ "$deploy_mode" = ordinary ] || { deploy_usage; return 2; }
        deploy_mode=preview ;;
      -e|--extra-vars)
        [ "$#" -ge 2 ] || { deploy_usage; return 2; }
        shift
        validate_extra_vars "$1" || return 2 ;;
      --extra-vars=*) validate_extra_vars "${1#--extra-vars=}" || return 2 ;;
      -v|-vv|-vvv|-vvvv|--verbose|--diff|-D) ;;
      *) deploy_usage; return 2 ;;
    esac
    shift
  done
}
validate_deploy_args "$@" || exit $?
if [ "$(id -u)" -eq 0 ]; then
  echo "Run as the GWAY operator, not root." >&2
  exit 1
fi
command -v ansible-playbook >/dev/null 2>&1 || {
  echo "ansible-playbook is required; on Ubuntu 22.04 install it with: sudo apt install ansible-core" >&2
  exit 1
}
ansible_version=$(ansible-playbook --version 2>/dev/null | awk '
  NR == 1 && match($0, /(core |ansible-playbook )[0-9]+\.[0-9]+/) {
    version = substr($0, RSTART, RLENGTH)
    sub(/^(core |ansible-playbook )/, "", version)
    print version
    exit
  }
')
ansible_major=${ansible_version%%.*}
ansible_minor=${ansible_version#*.}
if [ -z "$ansible_version" ] ||
   [ "$ansible_major" -lt 2 ] ||
   { [ "$ansible_major" -eq 2 ] && [ "$ansible_minor" -lt 12 ]; }; then
  printf '%s\n' "Ansible Core 2.12 or newer is required (detected: ${ansible_version:-unknown})." >&2
  printf '%s\n' "On Ubuntu 22.04 use: sudo apt install ansible-core (not the ansible metapackage)." >&2
  exit 1
fi
# All operator deployment paths share the existing stage/deploy lock.
# The managed 001 parent retains it through restart/verification/rollback;
# standalone invocations open the same inode themselves.
. "$ROOT/scripts/operator-deploy-lock.sh"
if [ "${GWAY_REMOTE_DEPLOY_LOCK_INHERITED:-0}" = "1" ]; then
  operator_deploy_lock_acquire inherited
else
  operator_deploy_lock_acquire
fi

# Opt-in immutable staging only: do not change the installed zipapp or Mobile API.
if [ "$deploy_mode" = stage ]; then
  exec ansible-playbook "$ROOT/ansible/playbooks/stage-release.yml" -i localhost, -c local
fi

# Preview/list/help modes never enter the Watchtower transaction or update hints.
if [ "$deploy_mode" = preview ]; then
  exec ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
    -e "gway_remote_runner_user=$(id -un)" "$@"
fi

# A pending Watchtower transition cannot be certified or bypassed by
# GWAY_REMOTE_SKIP_MCP or the ordinary same-revision fast path.
if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
   [ -L /opt/gway-mcp/.runtime-transition.json ]; then
  echo "Unfinished Watchtower runtime transition; explicit recovery required." >&2
  exit 3
fi

# A failed/interrupted package transaction cannot be reported healthy by the
# same-revision fast path. Recovery is explicit under the installer lock.
if [ -e /opt/gway-remote/.executor-update.json ] ||
   [ -L /opt/gway-remote/.executor-update.json ]; then
  echo "Unfinished executor package transaction; explicit installer recovery required." >&2
  exit 3
fi

# On a Watchtower with an already provisioned and enabled private OAuth link,
# converge its isolated MCP release through Ansible before the ordinary
# same-revision fast path. Do not infer Watchtower from a hostname.
if [ "${GWAY_REMOTE_SKIP_MCP:-0}" != "1" ] &&
   [ -f /etc/gway-mcp-gateway/link.env ] &&
   [ -f /etc/systemd/system/gway-mcp-link.service ] &&
   systemctl is-enabled --quiet gway-mcp-link.service; then
  # Explicit role options must not silently activate Watchtower as well.
  if [ "$#" -ne 0 ]; then
    echo "Watchtower activation requires a no-argument deployment; use GWAY_REMOTE_SKIP_MCP=1 for explicit local provisioning" >&2
    exit 2
  fi
  # The Watchtower supervisor must release and reacquire its own lock.
  # A managed 001 parent cannot hand its retained descriptor to that path.
  if [ "${GWAY_REMOTE_DEPLOY_LOCK_INHERITED:-0}" = "1" ]; then
    echo "Watchtower transaction requires its standalone operator lock" >&2
    exit 3
  fi
  revision=$(git -C "$ROOT" rev-parse --verify HEAD)
  git -C "$ROOT" diff --quiet "$revision" -- scripts/watchtower-mcp-transaction.sh || exit 3
  . "$ROOT/scripts/watchtower-mcp-transaction.sh"
  watchtower_mcp_transaction "$ROOT" "$revision"
fi

# Fast-path identity comes only from the root-owned installed policy, never
# environment variables or an operator-writable checkout. Missing policy
# disables the fast path so Ansible can provision it during bootstrap.
verify_node_worker_import() {
  node_name=$(hostname -s) || return 1
  if ! printf '%s\n' "$node_name" | grep -Eq '^gway-[0-9]+$'; then
    return 0
  fi
  selected=$(/usr/bin/python3 -c '
import json, os, pwd, stat, sys
p = "/etc/gway-remote/executor-identity.json"
try:
    d = os.open("/etc/gway-remote", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(d)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("unsafe identity directory")
        fd = os.open("executor-identity.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=d)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("unsafe identity policy")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(1025)
            if len(raw) > 1024:
                raise ValueError("oversized identity policy")
            obj = json.loads(raw)
            if type(obj) is not dict or set(obj) != {"user"}:
                raise ValueError("invalid identity policy")
            user = obj["user"]
            if type(user) is not str or not user or user == "root":
                raise ValueError("invalid executor user")
            if pwd.getpwnam(user).pw_uid == 0:
                raise ValueError("root executor denied")
            print(user)
        finally:
            os.close(fd)
    finally:
        os.close(d)
except (OSError, ValueError, TypeError, KeyError):
    sys.exit(1)
' "$node_name") || return 1
  if [ "$selected" = "$(id -un)" ]; then
    env PYTHONPATH=/opt/gway-remote /usr/bin/python3 -c 'import gway_remote.node_exec_worker' >/dev/null 2>&1
  else
    sudo -n -u "$selected" env PYTHONPATH=/opt/gway-remote /usr/bin/python3 -c 'import gway_remote.node_exec_worker' >/dev/null 2>&1
  fi
}

# This marker is only a hint: verify the installed CLI and committed receiver
# using the same verifier as the protected controller deployment receipt.
verify_installed_source() {
  /usr/bin/python3 -I -B - "$ROOT" "$revision" <<'PYVERIFY'
import sys
sys.path.insert(0, sys.argv[1])
from gway_remote.controller_release import installed_package_matches
sys.exit(0 if installed_package_matches(sys.argv[1], sys.argv[2]) else 1)
PYVERIFY
}

revision=$(git -C "$ROOT" rev-parse --verify HEAD)
marker="$HOME/.local/state/gway-remote/deployed-commit"
if [ "$#" -eq 0 ] &&
   [ ! -e /opt/gway-remote/.executor-identity-transition.json ] &&
   [ ! -L /opt/gway-remote/.executor-identity-transition.json ] &&
   [ "${GWAY_REMOTE_FORCE_CLI_REPAIR:-0}" != "1" ] &&
   [ "$(cat "$marker" 2>/dev/null || true)" = "$revision" ] &&
   [ -x /usr/local/bin/gway-remote ] &&
   verify_installed_source &&
   status_json=$(/usr/local/bin/gway-remote status --json) &&
   printf '%s\n' "$status_json" | /usr/bin/python3 -c 'import json,sys; assert json.load(sys.stdin)["schema"] == "gway-remote/status/v1"' 2>/dev/null &&
   verify_node_worker_import; then
  if [ -n "${GWAY_REMOTE_DEPLOY_NOOP_FILE:-}" ]; then
    printf 'skipped\n' > "$GWAY_REMOTE_DEPLOY_NOOP_FILE"
  fi
  printf 'GWay Remote revision %s already installed and healthy; skipped Ansible.\n' "$revision"
  exit 0
fi
if [ "${GWAY_REMOTE_FORCE_CLI_REPAIR:-0}" = "1" ] || ! verify_installed_source; then
  # The archive pointer may be unchanged after rollback or CLI drift.
  ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
    -e "gway_remote_runner_user=$(id -un)" -e gway_remote_force_cli_repair=true "$@"
else
  ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
    -e "gway_remote_runner_user=$(id -un)" "$@"
fi
# Only the ordinary managed deployment can certify the default installation.
if [ "$#" -eq 0 ]; then
  verify_installed_source || { echo "Installed CLI/package does not match committed source" >&2; exit 3; }
  mkdir -p "$(dirname "$marker")"
  tmp=$(mktemp "${marker}.XXXXXX")
  printf '%s\n' "$revision" > "$tmp"
  mv -f "$tmp" "$marker"
fi
