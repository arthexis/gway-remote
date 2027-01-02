# Sourced by deploy.sh and the pinned Watchtower main-push installer.
# Both callers run with set -eu and hold the ordinary lock on fd 9.
# A child process cannot close that descriptor for the waiting controller.
watchtower_event_visible() {
  observed=$(timeout 5s sudo -n /usr/bin/journalctl --namespace=gway-mcp-deploy --no-pager \
    --unit="$1" --since '20 min ago' --output=cat --grep="^$2$" -n 1 2>/dev/null) || return 1
  [ "$observed" = "$2" ]
}

watchtower_mcp_transaction() {
  [ "$#" -eq 2 ] && [ "$(git -C "$1" rev-parse --verify HEAD)" = "$2" ] || exit 3
  operator_deploy_lock_acquire inherited
  held_inode=$(operator_deploy_lock_inode)
  operator=$(id -un)
  # The installed root helpers and playbooks must come from the pinned tree.
  git -C "$1" diff --quiet "$2" -- scripts/stage-mcp-runtime.py \
    scripts/verify-mcp-writer.py scripts/mcp-deployment-receipt.py ansible/playbooks/watchtower-mcp-supervisor.yml \
    deploy/mcp-bearer/gway-mcp-boot-reconciliation.service deploy.sh scripts/watchtower-mcp-transaction.sh scripts/operator-deploy-lock.sh || exit 3
  # Send only reviewed fields to the named journal socket. LogNamespace=
  # would also redirect raw subprocess output and change mount isolation.
  deploy_namespace=
  deploy_options=
  if [ -f /etc/systemd/journald@gway-mcp-deploy.conf.d/60-retention.conf ]; then
    deploy_namespace=--namespace=gway-mcp-deploy
    # The real unit checks send failures itself. A socket stop must not kill a live transition.
    deploy_options="--property=Wants=systemd-journald@gway-mcp-deploy.socket --property=After=systemd-journald@gway-mcp-deploy.socket --setenv=GWAY_MCP_DEPLOY_EVENTS=1 --property=StandardOutput=null --property=StandardError=null"
    # Require a round trip under the operator identity before helper installation.
    probe_id=$(/usr/bin/python3 -I -c 'import uuid; print(uuid.uuid4().hex)') || exit 3
    probe_unit=gway-mcp-event-probe-$probe_id.service
    if ! timeout 15s sudo -n /usr/bin/systemd-run --unit="$probe_unit" --wait --collect \
      --uid="$operator" --property=Type=exec --property=RuntimeMaxSec=8s \
      --property=Requires=systemd-journald@gway-mcp-deploy.socket \
      --property=After=systemd-journald@gway-mcp-deploy.socket \
      --property=StandardOutput=null --property=StandardError=null \
      /usr/bin/python3 -IB -c '
import socket, sys, time
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
    client.setblocking(False)
    packet = "PRIORITY=6\nSYSLOG_IDENTIFIER=gway-mcp-deploy\nMESSAGE=gway_mcp_probe_v1 " + sys.argv[1] + "\n"
    client.sendto(packet.encode("ascii"), "/run/systemd/journal.gway-mcp-deploy/socket")
    time.sleep(0.5)
' "$probe_id" >/dev/null 2>&1 || ! watchtower_event_visible "$probe_unit" "gway_mcp_probe_v1 $probe_id"; then
      echo "Watchtower journal preflight failed before preparation" >&2
      exit 3
    fi
  fi
  ansible-playbook "$1/ansible/playbooks/watchtower-mcp-supervisor.yml" -i localhost, -c local \
    -e "mcp_operator=$operator"
  if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
     [ -L /opt/gway-mcp/.runtime-transition.json ]; then
    # Reuse the installed bounded recovery unit. It acquires both existing
    # locks and verifies the durable phase before touching services or fences.
    recovery_baseline=$(readlink /opt/gway-mcp/current)
    exec 9>&-
    if sudo -n /usr/bin/systemctl start gway-mcp-boot-reconciliation.service; then
      :
    else
      # Only report fixed checkpoints from this failed service invocation.
      # The service's private journal may contain sensitive exceptions.
      recovery_invocation=$(systemctl show -p InvocationID --value gway-mcp-boot-reconciliation.service 2>/dev/null || :)
      if printf '%s\n' "$recovery_invocation" | grep -Eq '^[0-9a-f]{32}$'; then
        recovery_pattern='^watchtower_recovery_(phase (prepared|compatible|frozen|verified)|step restored_pointer_and_units)$'
        timeout 5s sudo -n /usr/bin/journalctl --no-pager --output=cat \
          "_SYSTEMD_INVOCATION_ID=$recovery_invocation" --grep="$recovery_pattern" -n 2 2>/dev/null | \
          grep -E "$recovery_pattern" >&2 || :
      fi
      echo "Watchtower recovery unresolved; inspect the local recovery service and retained journal" >&2
      return 3
    fi
    operator_deploy_lock_acquire existing
    [ "$(operator_deploy_lock_inode)" = "$held_inode" ] || { echo "Deployment lock replaced during recovery" >&2; return 3; }
    if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
       [ -L /opt/gway-mcp/.runtime-transition.json ]; then
      echo "Watchtower recovery did not clear the verified transition" >&2
      return 3
    fi
    if [ "${GWAY_DEPLOY_PARALLEL:-false}" = true ] &&
       [ "$(readlink /opt/gway-mcp/current)" != "$recovery_baseline" ]; then
      echo "Watchtower baseline changed during recovery; replan before deployment" >&2
      return 3
    fi
    [ "$(git -C "$1" rev-parse --verify HEAD)" = "$2" ] || return 3
    /usr/bin/python3 -IB "$1/scripts/backend_publication.py" watchtower "$2" || return 3
    echo "Watchtower recovery verified; continuing reviewed deployment"
  fi
  # The supervisor owns the same lock. Never hold our descriptor while
  # waiting for it; the local transaction rechecks the journal after locking.
  attempt=$(/usr/bin/python3 -I -c 'import uuid; print(uuid.uuid4().hex)')
  exec 9>&-
  if sudo -n /usr/bin/systemd-run --unit=gway-mcp-transaction --wait --collect $deploy_options \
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
    marker="gway_mcp_transaction $attempt (configuration|admission|checkout|ansible|cleanup|postcheck|complete)"
    receipt="gway_mcp_failure_v1 $attempt [0-9a-f]{40} (configuration|admission|checkout|publication|ansible|cleanup|postcheck|complete) (permission|missing|os_error|runtime|invalid|other|exit_-?[0-9]{1,3})"
    pattern="^($marker|$receipt)$"
    sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service $deploy_namespace --no-pager \
      --since '20 min ago' --output=cat --grep="$pattern" -n 8 2>/dev/null | \
      grep -E "$pattern" >&2 || :
    if [ -n "$deploy_namespace" ]; then
      # Reuse the inspector's static label allowlist without elevating checkout code.
      timeout 5s sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service "$deploy_namespace" \
        --no-pager --output=json --output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID -n 250 \
        SYSLOG_IDENTIFIER=gway-mcp-deploy 2>/dev/null | /usr/bin/python3 -IB -c '
import json, runpy, sys
report = runpy.run_path(sys.argv[1])["selected_supervisor"](sys.stdin)
if report.get("attempt") == sys.argv[2]:
    for failure in report["failures"]:
        if "task" in failure:
            print(json.dumps(failure, sort_keys=True))
' "$1/scripts/stage-mcp-runtime.py" "$attempt" >&2 2>/dev/null || :
      fallback="^(gway_mcp_fallback_v1 $attempt [0-9a-f]{40} (configuration|admission|checkout|publication|ansible|cleanup|postcheck|complete) (permission|missing|os_error|runtime|invalid|other|exit_-?[0-9]{1,3})|gway_mcp_transport_v1 $attempt (configuration|admission|checkout|ansible|cleanup|postcheck|complete|task|witness))$"
      timeout 5s sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service --no-pager \
        --since '20 min ago' --output=cat --grep="$fallback" -n 8 2>/dev/null | grep -E "$fallback" >&2 || :
    fi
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
  if [ -n "$deploy_namespace" ] && ! watchtower_event_visible gway-mcp-transaction.service "gway_mcp_transaction $attempt complete"; then
    echo "Watchtower transaction returned without retained completion evidence; inspect before retry" >&2
    exit 3
  fi
  # Ansible's default callback quotes the fixed message. Never copy raw
  # journal output to Actions, even if journald ignores the filter.
  pattern="^[[:space:]]*\"msg\": \"gway_mcp_compatible $attempt $2\"[[:space:]]*$"
  if timeout 5s sudo -n /usr/bin/journalctl --unit=gway-mcp-transaction.service $deploy_namespace --no-pager \
      --since '20 min ago' --output=cat --grep="$pattern" -n 2 2>/dev/null | \
      grep -Eq "$pattern"; then
    printf 'watchtower_compatible_archived=%s\n' "$2"
  else
    echo 'watchtower_compatible_archived=unobserved'
  fi
}
