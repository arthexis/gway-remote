#!/bin/bash
# Isolated GitHub-hosted VM only: no production paths, units or credentials.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
root=$(mktemp -d)
name="gway-ci-recovery-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
worker="$name-worker"
recovery="$name.service"
cleanup() {
    sudo systemctl stop "$worker.service" "$recovery" 2>/dev/null || true
    sudo rm -f "/run/systemd/system/$recovery"
    sudo systemctl daemon-reload
    rm -rf "$root"
}
trap cleanup EXIT
touch "$root/deploy.lock"
chmod 600 "$root/deploy.lock"
cat > "$root/fixture.py" <<'PY'
import importlib.util
import os
from pathlib import Path
import sys
import time
spec = importlib.util.spec_from_file_location("stager", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])
with module.existing_deployment_lock(root / "deploy.lock", os.geteuid()):
    if sys.argv[3] == "recover":
        (root / "journal").unlink()
    else:
        (root / "journal").touch()
        (root / "ready").touch()
        time.sleep(60)
if sys.argv[3] == "recover":
    (root / "recovered").touch()
PY
stager="$PWD/scripts/stage-mcp-runtime.py"
sudo tee "/run/systemd/system/$recovery" >/dev/null <<EOF
[Unit]
Description=Isolated CI recovery fixture
ConditionPathExists=$root/journal
[Service]
Type=oneshot
User=$(id -un)
ExecStart=/usr/bin/python3 -I $root/fixture.py $stager $root recover
TimeoutStartSec=15s
EOF
sudo systemctl daemon-reload
wait_file() {
    for _ in $(seq 1 100); do
        test ! -f "$1" || return 0
        sleep 0.2
    done
    echo "Missing expected fixture marker: $1" >&2
    return 1
}
start_worker() {
    sudo systemd-run --unit="$worker" --collect --uid="$(id -un)" \
        --property=Type=exec --property=KillMode=control-group \
        --property=RuntimeMaxSec="$1" --property=OnFailure="$recovery" \
        --property="ExecStopPost=+/usr/bin/systemctl start --no-block $recovery" \
        /usr/bin/python3 -I "$root/fixture.py" "$stager" "$root" work
    wait_file "$root/ready"
    if flock -n "$root/deploy.lock" true; then
        echo "Concurrent deployment acquired supervisor lock" >&2
        exit 1
    fi
}
# systemd-run has already exited: local ownership survives its client.
start_worker 45s
sudo systemctl kill --signal=SIGKILL "$worker.service"
wait_file "$root/recovered"
test ! -e "$root/journal"
flock -n "$root/deploy.lock" true
# Boot reconciliation shares the same conditioned unit and is idempotent.
sudo systemctl start "$recovery"
test ! -e "$root/journal"
# A service runtime timeout must invoke the same failure path.
worker="$name-timeout"
rm -f "$root/ready" "$root/recovered"
start_worker 5s
wait_file "$root/recovered"
test ! -e "$root/journal"
flock -n "$root/deploy.lock" true
# A deliberate stop is not necessarily classified as a failed service.
worker="$name-stop"
rm -f "$root/ready" "$root/recovered"
start_worker 45s
sudo systemctl stop "$worker.service"
wait_file "$root/recovered"
test ! -e "$root/journal"
flock -n "$root/deploy.lock" true
echo "Verified supervisor lock, disconnected client, SIGKILL, timeout and explicit stop recovery."
