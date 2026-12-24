#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
deploy_helper() {
  /usr/bin/python3 -I -B "$ROOT/gway_remote/deploy_entrypoint.py" "$@"
}

# Validate all arguments and prerequisites before any lock or host effects.
deploy_mode=$(deploy_helper preflight "$@")

# Retain the same operator lock and inherited descriptor through every effect.
. "$ROOT/scripts/operator-deploy-lock.sh"
if [ "${GWAY_REMOTE_DEPLOY_LOCK_INHERITED:-0}" = "1" ]; then
  operator_deploy_lock_acquire inherited
else
  operator_deploy_lock_acquire
  if [ "$(hostname -s)" = gway-001 ] && [ "$deploy_mode" != preview ]; then
    (cd "$ROOT" && /usr/bin/python3 -IB gway_remote/canary_deploy.py)
  fi
fi

# --stage-release and read-only preview never activate Watchtower or publish hints.
case "$deploy_mode" in
  stage)
    exec ansible-playbook "$ROOT/ansible/playbooks/stage-release.yml" -i localhost, -c local ;;
  preview)
    exec ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
      -e "gway_remote_runner_user=$(id -un)" "$@" ;;
  ordinary) ;;
  *) exit 2 ;;
esac

# The supervisor must release/reacquire fd 9 in this shell, not a child.
profile=$(deploy_helper ordinary-profile "$@")
revision=$(git -C "$ROOT" rev-parse --verify HEAD)
if [ "$profile" = watchtower ]; then
  git -C "$ROOT" diff --quiet "$revision" -- scripts/watchtower-mcp-transaction.sh || exit 3
  . "$ROOT/scripts/watchtower-mcp-transaction.sh"
  watchtower_mcp_transaction "$ROOT" "$revision"
elif [ "$profile" != local ]; then
  exit 2
fi

if [ "$#" -eq 0 ] && deploy_helper can-skip "$revision"; then
  if [ -n "${GWAY_REMOTE_DEPLOY_NOOP_FILE:-}" ]; then
    printf 'skipped\n' > "$GWAY_REMOTE_DEPLOY_NOOP_FILE"
  fi
  printf 'GWay Remote revision %s already installed; CLI/worker checks passed, skipped Ansible.\n' "$revision"
  exit 0
fi
if [ "${GWAY_REMOTE_FORCE_CLI_REPAIR:-0}" = "1" ] || ! deploy_helper installed-match "$revision"; then
  ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
    -e "gway_remote_runner_user=$(id -un)" -e gway_remote_force_cli_repair=true "$@"
else
  ansible-playbook "$ROOT/ansible/playbook.yml" -i 'gway_remote,' -c local \
    -e "gway_remote_runner_user=$(id -un)" "$@"
fi
# Only the ordinary default installation can publish the mutable hint.
if [ "$#" -eq 0 ]; then
  deploy_helper record "$revision"
fi
