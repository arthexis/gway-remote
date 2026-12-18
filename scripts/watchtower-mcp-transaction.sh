# Sourced by deploy.sh and the pinned Watchtower main-push installer.
# Both callers run with set -eu and hold the ordinary lock on fd 9.
# A child process cannot close that descriptor for the waiting controller.
watchtower_mcp_transaction() {
  { [ "$#" -eq 2 ] || [ "$#" -eq 3 ]; } && [ "$(git -C "$1" rev-parse --verify HEAD)" = "$2" ] || exit 3
  flock -n 9 || { echo "Watchtower deployment lock required" >&2; exit 3; }
  correlation=${3:-$(/usr/bin/python3 -c 'import uuid; print(uuid.uuid4().hex)')}
  operator=$(id -un)
  operator_home=$(/usr/bin/python3 -c 'import os,pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')
  if [ "$HOME" != "$operator_home" ]; then
    echo "Deployment HOME differs from configured operator home" >&2
    exit 2
  fi
  # The installed root helpers and playbooks must come from the pinned tree.
  git -C "$1" diff --quiet "$2" -- scripts/stage-mcp-runtime.py \
    scripts/mcp-deployment-receipt.py ansible/playbooks/watchtower-mcp-supervisor.yml \
    deploy/mcp-bearer/gway-mcp-boot-reconciliation.service deploy.sh scripts/watchtower-mcp-transaction.sh || exit 3
  if [ -e /opt/gway-mcp/.runtime-transition.json ] ||
     [ -L /opt/gway-mcp/.runtime-transition.json ]; then
    echo "Pending Watchtower recovery under deployment lock" >&2
    exit 3
  fi
  ansible-playbook "$1/ansible/playbooks/watchtower-mcp-supervisor.yml" -i localhost, -c local \
    -e "mcp_operator=$operator"
  # The supervisor owns the same lock. Never hold our descriptor while
  # waiting for it; the local transaction rechecks the journal after locking.
  exec 9>&-
  sudo -n /usr/bin/systemd-run --unit=gway-mcp-transaction --wait --collect \
    --uid="$operator" --working-directory=/ \
    --property=Type=exec --property=RuntimeMaxSec=900s \
    --property=TimeoutStopSec=30s --property=KillMode=control-group \
    --property=OnFailure=gway-mcp-boot-reconciliation.service \
    --property="ExecStopPost=+/usr/bin/systemctl start --no-block gway-mcp-boot-reconciliation.service" \
    /usr/bin/python3 -I /usr/local/libexec/gway-mcp-recovery-stager \
    --supervised-deploy --source "$1" --revision "$2" --notification-correlation "$correlation"
  # Preserve ordinary deployment serialization for subsequent convergence.
  exec 9<>"$HOME/.local/state/gway-remote/deploy.lock"
  flock -n 9 || { echo "GWay Remote deployment/prune already running" >&2; exit 3; }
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
}
