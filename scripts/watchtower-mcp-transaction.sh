# Sourced by deploy.sh and the pinned Watchtower main-push installer.
# Both callers run with set -eu and hold the ordinary lock on fd 9.
# A child process cannot close that descriptor for the waiting controller.
watchtower_mcp_transaction() {
  [ "$#" -eq 2 ] && [ "$(git -C "$1" rev-parse --verify HEAD)" = "$2" ] || exit 3
  operator_deploy_lock_acquire inherited
  held_inode=$(operator_deploy_lock_inode)
  operator=$(id -un)
  # The installed root helpers and playbooks must come from the pinned tree.
  git -C "$1" diff --quiet "$2" -- scripts/stage-mcp-runtime.py \
    scripts/verify-mcp-writer.py scripts/mcp-deployment-receipt.py ansible/playbooks/watchtower-mcp-supervisor.yml \
    deploy/mcp-bearer/gway-mcp-boot-reconciliation.service deploy.sh scripts/watchtower-mcp-transaction.sh scripts/operator-deploy-lock.sh || exit 3
  if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
     [ -L /opt/gway-mcp/.runtime-transition.json ]; then
    echo "Pending Watchtower recovery under deployment lock" >&2
    exit 3
  fi
  ansible-playbook "$1/ansible/playbooks/watchtower-mcp-supervisor.yml" -i localhost, -c local \
    -e "mcp_operator=$operator"
  # The supervisor owns the same lock. Never hold our descriptor while
  # waiting for it; the local transaction rechecks the journal after locking.
  attempt=$(/usr/bin/python3 -I -c 'import uuid; print(uuid.uuid4().hex)')
  exec 9>&-
  if sudo -n /usr/bin/systemd-run --unit=gway-mcp-transaction --wait --collect \
    --setenv="GWAY_MCP_TRANSACTION_ATTEMPT=$attempt" \
    --uid="$operator" --working-directory=/ \
    --property=Type=exec --property=RuntimeMaxSec=900s \
    --property=TimeoutStopSec=30s --property=KillMode=control-group \
    --property=OnFailure=gway-mcp-boot-reconciliation.service \
    --property="ExecStopPost=+/usr/bin/systemctl start --no-block gway-mcp-boot-reconciliation.service" \
    /usr/bin/python3 -I /usr/local/libexec/gway-mcp-recovery-stager \
    --supervised-deploy --source "$1" --revision "$2"; then
    :
  else
    transaction_rc=$?
    # The child journal can contain private Ansible diagnostics. Export only
    # exact phase markers for this attempt, never raw text or exceptions.
    pattern="^gway_mcp_transaction $attempt (configuration|admission|checkout|ansible|cleanup|postcheck|complete)$"
    sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service --no-pager \
      --since '20 min ago' --output=cat --grep="$pattern" -n 8 2>/dev/null | \
      grep -E "$pattern" >&2 || :
    echo "Watchtower supervised transaction failed (exit $transaction_rc); reconcile before retry" >&2
    return "$transaction_rc"
  fi
  # Preserve ordinary deployment serialization for subsequent convergence.
  operator_deploy_lock_acquire existing
  [ "$(operator_deploy_lock_inode)" = "$held_inode" ] || { echo "Deployment lock replaced during supervisor handoff" >&2; exit 3; }
  if [ "$(git -C "$1" rev-parse --verify HEAD)" != "$2" ] ||
     [ "$(readlink /opt/gway-mcp/current)" != "releases/$2" ]; then
    echo "Watchtower revision changed during supervisor handoff" >&2
    exit 3
  fi
  if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
     [ -L /opt/gway-mcp/.runtime-transition.json ]; then
    echo "Unfinished Watchtower runtime transition; explicit recovery required." >&2
    exit 3
  fi
  # Ansible's default callback quotes the fixed message. Never copy raw
  # journal output to Actions, even if journald ignores the filter.
  pattern="^[[:space:]]*\"msg\": \"gway_mcp_compatible $attempt $2\"[[:space:]]*$"
  if timeout 5s sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service --no-pager \
      --since '20 min ago' --output=cat --grep="$pattern" -n 2 2>/dev/null | \
      grep -Eq "$pattern"; then
    printf 'watchtower_compatible_archived=%s\n' "$2"
  else
    echo 'watchtower_compatible_archived=unobserved'
  fi
}
