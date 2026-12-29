#!/usr/bin/env bash
set -euo pipefail
# Check deployment prerequisites
[ "$(id -u)" -ne 0 ] || { echo "Run as the GWAY operator, not root." >&2; exit 2; }
command -v ansible-playbook
command -v sudo
test -f deploy.sh
# Admission precedes any rollback preparation, token read or service effect.
# The shell retains fd 9 through the final isolated MCP convergence.
. scripts/operator-deploy-lock.sh
operator_deploy_lock_acquire
if [ "$(hostname -s)" = gway-001 ] || [ "${RUNNER_NAME:-}" = gway-001 ]; then
  python3 -IB gway_remote/canary_deploy.py
fi
python3 -IB scripts/backend_publication.py controller "$GITHUB_SHA"
# Both preflight and activation query the operator user service.
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
scoped=false
if [[ -n "${GITHUB_ACTIONS:-}" || -n "${REQUESTED_MODE:-}" ]]; then
  case "${REQUESTED_MODE:-}:${LOCAL_DEPLOY:-}:${WATCHTOWER_DEPLOY:-}" in
    deploy:true:true) ;;
    deploy-gway-001-only:true:false)
      scoped=true
      [[ "$(hostname -s)" == gway-001 && "$(id -un)" == arthe ]]
      python3 -IB scripts/controller_scope.py before
      ;;
    *) echo "Deployment scope mismatch" >&2; exit 2 ;;
  esac
fi
# Watchtower has its own supervised lock handoff, not the retained 001 path.
if [ "${GWAY_REMOTE_SKIP_MCP:-0}" != "1" ] &&
   [ -f /etc/gway-mcp-gateway/link.env ] &&
   [ -f /etc/systemd/system/gway-mcp-link.service ] &&
   systemctl is-enabled --quiet gway-mcp-link.service; then
  echo "Managed 001 deploy cannot own the Watchtower transaction" >&2
  exit 3
fi

set -euo pipefail
# Transactional install, restart and authenticated health
python3 - <<'PY'
import os
import json
import pathlib
import subprocess
import tempfile
from gway_remote.deployment import deploy, local_api_token
from gway_remote.controller_release import record_verified_deployment, verified_noop

def run(*args):
    # Keep the same descriptor live during synchronous external effects,
    # including rollback and verified receipt publication.
    subprocess.run(args, check=True, pass_fds=(9,))

def install():
    with tempfile.TemporaryDirectory() as temp:
        marker = pathlib.Path(temp) / "no-op"
        env = os.environ.copy()
        env["GWAY_REMOTE_DEPLOY_NOOP_FILE"] = str(marker)
        env["GWAY_REMOTE_DEPLOY_LOCK_INHERITED"] = "1"
        # A rollback may leave the old installer hint at the failed revision.
        env["GWAY_REMOTE_FORCE_CLI_REPAIR"] = (
            "0" if verified_noop(pathlib.Path.cwd(), os.environ.get("GITHUB_SHA")) else "1")
        subprocess.run(["sh", "deploy.sh"], check=True, env=env, pass_fds=(9,))
        return not (marker.is_file() and marker.read_text().strip() == "skipped")

deploy(token=local_api_token(), install=install, revision=os.environ.get("GITHUB_SHA"), execute=run,
       record_verified=lambda revision, digest: record_verified_deployment(
           pathlib.Path.cwd(), revision, digest, execute=run))
status = subprocess.run(["/usr/local/bin/gway-remote", "status", "--json"],
                        check=True, capture_output=True, text=True, pass_fds=(9,))
if json.loads(status.stdout).get("schema") != "gway-remote/status/v1":
    raise RuntimeError("Installed CLI health check failed")
# Converge isolated gway-001 MCP runtime while the same lock is still held.
run("ansible-playbook", "ansible/playbooks/gway001-mcp-runtime.yml", "-i", "localhost,", "-c", "local",
    "-e", "mcp_target_sha=" + os.environ["GITHUB_SHA"])
PY
if [[ "$scoped" == true ]]; then
  python3 -IB scripts/controller_scope.py after
fi
