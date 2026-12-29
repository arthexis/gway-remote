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
    # Privileged stage-only fixture is intentionally root-owned.
    sudo rm -rf -- "$root/privileged-stage"
    rm -rf "$root"
}
trap cleanup EXIT
touch "$root/deploy.lock"
chmod 600 "$root/deploy.lock"
cat > "$root/fixture.py" <<'PY'
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("stager", sys.argv[1])
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
sys.path.insert(0, str(Path(sys.argv[1]).parents[1]))
from gway_remote.watchtower_exec_transport import RequestLedger
from gway_remote.watchtower_exec_update_gate import transition_all

root = Path(sys.argv[2])
mode = sys.argv[3]
prefix = root / "runtime"
units = root / "units"
previous, candidate = "a" * 40, "b" * 40
key = "d" * 32
journal = prefix / stage.JOURNAL


def setup(phase):
    units.mkdir(exist_ok=True)
    for revision in (previous, candidate):
        release = prefix / "releases" / revision
        files = {"gway_remote/__init__.py": "LIVE_PACKAGE_COMPATIBILITY = 1" if phase == "compatible" else "",
                 "gway_remote/watchtower_exec_update_gate.py": "# fixture"}
        for name in stage.UNIT_MODULES:
            files["deploy/mcp-bearer/" + name] = revision
            (units / name).write_text(previous)
            (units / name).chmod(0o644)
        for name, data in files.items():
            path = release / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        manifest = {name: hashlib.sha256(data.encode()).hexdigest() for name, data in files.items()}
        (release / "manifest.json").write_text(json.dumps({"revision": revision, "sha256": manifest}))
    stage.switch_pointer(prefix, previous)
    if not (root / "history").exists():
        ledger.reserve(request_id=key, node="gway-001", command="true", principal="synthetic",
                       host_key_sha256="a"*64,
                       expires_at=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
        (root / "history").write_text(repr(ledger.get(key)))


def barrier():
    (root / "interrupted").write_bytes(journal.read_bytes())
    (root / "ready").touch()
    time.sleep(90)
    raise AssertionError("worker should have been interrupted")


def gate(path, record, operation):
    assert path == prefix
    result = transition_all(ledger, {}, operation, record["token"])
    if (mode, operation) in (("prepared", "freeze"), ("verified", "thaw")):
        barrier()  # SQLite committed, stager has no acknowledgement.
    return result


def health():
    assert all((units / n).read_text() == stage.current_revision(prefix) for n in stage.UNIT_MODULES)
    try:
        with stage.transition_lock(prefix):
            raise AssertionError("transition lock lost during health verification")
    except BlockingIOError:
        pass


def systemctl(argv, **options):
    if argv[0] == "/usr/bin/python3":
        assert argv[2:] == ["/usr/local/libexec/gway-mcp-writer-policy", "--restore", "gateway", "link"]
        return
    assert argv[0] == "/usr/bin/systemctl" and argv[1] in ("daemon-reload", "restart")
    assert stage.current_revision(prefix) == previous
    if argv[1] == "restart":
        assert argv[2] in stage.UNIT_MODULES


with stage.existing_deployment_lock(root / "deploy.lock", os.geteuid()):
    ledger = RequestLedger(root / "requests.sqlite3")
    # Substitute host-facing effects only. The state machine, locks,
    # manifests, pointer, unit bytes and SQLite gate are real.
    with (patch.object(stage, "gate_call", gate),
          patch.object(stage, "verify_watchtower_http", health),
          patch.object(stage, "verify_processes"),
          patch.object(stage, "recovery_receipt") as receipt,
          patch.object(stage.subprocess, "run", side_effect=systemctl) as calls):
        if mode == "recover":
            record = stage.read_journal(prefix)
            expected = record["selected"] if record["phase"] == "verified" else previous
            assert stage.reconcile_watchtower(prefix, units)
            assert stage.current_revision(prefix) == expected
            health_after = [(units / n).read_text() for n in stage.UNIT_MODULES]
            assert all(value == expected for value in health_after)
            assert ledger.transition_owner_status(record["token"])["frozen"] is False
            assert repr(ledger.get(key)) == (root / "history").read_text()
            if record["phase"] in ("prepared", "verified"):
                calls.assert_not_called()
                raw = (root / "interrupted").read_bytes()
                directory = ".runtime-preparation-receipts" if record["phase"] == "prepared" else ".runtime-transition-receipts"
                assert (prefix / directory / (hashlib.sha256(raw).hexdigest() + ".json")).read_bytes() == raw
            else:
                assert calls.call_count == 4
                assert calls.call_args_list[1].args[0][3] == "--restore"
                receipt.assert_called_once_with(record["token"], "rollback_healthy")
            assert not journal.exists()
            assert not stage.reconcile_watchtower(prefix, units)
        else:
            token = hashlib.sha256(mode.encode()).hexdigest()[:32]
            setup(mode)
            stage.transition(prefix, "begin", candidate, token, previous=previous, supervised=True,
                             unit_root=units, maintenance_transition=True)
            stage.transition(prefix, "activate", candidate, token, unit_root=units)
            for name in stage.UNIT_MODULES:
                (units / name).write_text(candidate)
            if mode == "verified":
                stage.transition(prefix, "finish", candidate, token, unit_root=units, verified=True)
            if mode == "compatible":
                # Crash after pointer restoration but before all unit copies.
                stage.switch_pointer(prefix, previous)
                (units / next(iter(stage.UNIT_MODULES))).write_text(previous)
            barrier()
if mode == "recover":
    (root / "recovered").touch()
PY
stager="$PWD/scripts/stage-mcp-runtime.py"
python3 -IB scripts/test-ansible-descendants.py
# Run the real checkout and local Ansible handoff with a synthetic repository.
# Any attempt to run a mutable checkout or the newer revision fails.
source_root="$root/repo"
git init -q "$source_root"
mkdir -p "$source_root/ansible/playbooks" "$source_root/scripts" \
    "$source_root/gway_remote" "$source_root/deploy/mcp-bearer"
cp "$stager" "$source_root/scripts/stage-mcp-runtime.py"
cp "$PWD/scripts/ansible_transaction.py" "$source_root/scripts/"
# Exercise the same ancestry check against this isolated target's pointer.
sed "s|/opt/gway-mcp/current|$root/active-backend|g" "$PWD/scripts/backend_publication.py" > "$source_root/scripts/backend_publication.py"
cp "$PWD/gway_remote/release_artifacts.py" "$source_root/gway_remote/"
touch "$source_root/gway_remote/__init__.py"
cp "$PWD/gway_remote/node_exec_contract.py" "$source_root/gway_remote/"
cat > "$source_root/gway_remote/__main__.py" <<'PY'
import os
from .node_exec_contract import SCHEMA_VERSION
print(os.geteuid())
PY
cat > "$source_root/gway_remote/mcp_health_probe_recovery.py" <<'PY'
from .node_exec_contract import SCHEMA_VERSION
from .missing_probe_fixture import fail
PY
for module in mcp_http mcp_bearer_gateway mcp_link_http periodic_execution_health agentops_coordination agentops_status_channel; do
    printf '# isolated fixture\n' > "$source_root/gway_remote/$module.py"
done
printf '[Service]\n' > "$source_root/deploy/mcp-bearer/fixture.service"
play="$source_root/ansible/playbooks/watchtower-mcp.yml"
cat > "$play" <<'YML'
- hosts: localhost
  gather_facts: false
  tasks:
    - name: Require the supervised invocation
      ansible.builtin.assert:
        that: mcp_supervised | bool
    - name: Try to acquire the supervisor's existing lock
      ansible.builtin.command:
        argv: [/usr/bin/flock, -n, "{{ lookup('env', 'FIXTURE_DIR') }}/deploy.lock", /usr/bin/true]
      register: competing
      changed_when: false
      failed_when: competing.rc != 1
    - name: Read detached revision
      ansible.builtin.command:
        argv: [git, -C, "{{ playbook_dir }}", rev-parse, HEAD]
      register: pinned
      changed_when: false
    - name: Stage from the operator checkout as root (no activation)
      become: true
      ansible.builtin.command:
        argv: [/usr/bin/python3, -I, "{{ playbook_dir }}/../../scripts/stage-mcp-runtime.py",
               --source, "{{ playbook_dir }}/../..", --revision, "{{ pinned.stdout }}",
               --prefix, "{{ lookup('env', 'FIXTURE_DIR') }}/privileged-stage", --stage-only]
      changed_when: false
    - name: Confirm the operator-owned checkout is still unchanged
      ansible.builtin.command:
        argv: [git, -C, "{{ playbook_dir }}", status, --porcelain, --untracked-files=all]
      register: checkout_status
      changed_when: false
      failed_when: checkout_status.stdout != ""
    - name: Record the observed commit inside the disposable fixture
      ansible.builtin.copy:
        content: "{{ pinned.stdout }}"
        dest: "{{ lookup('env', 'FIXTURE_DIR') }}/observed"
        mode: '0600'
YML
git -C "$source_root" add .
git -C "$source_root" -c user.name=Fixture -c user.email=test@example.invalid commit -qm reviewed
revision=$(git -C "$source_root" rev-parse HEAD)
ln -s "releases/$revision" "$root/active-backend"
echo 'invalid playbook' > "$play"
git -C "$source_root" -c user.name=Fixture -c user.email=test@example.invalid commit -qam subsequent
cat > "$root/handoff.py" <<'PY'
import importlib.util
import os
from pathlib import Path
import sys
spec = importlib.util.spec_from_file_location("stager", sys.argv[1])
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
root = Path(os.environ["FIXTURE_DIR"])
stage.WATCHTOWER_ROOT = root / "runtime"
stage.supervised_deploy(root / "repo", sys.argv[2], root / "deploy.lock", os.geteuid())
PY
sudo systemd-run --unit="$name-handoff" --wait --collect --uid="$(id -un)" \
    --working-directory=/ --property=Type=exec --property=RuntimeMaxSec=60s \
    --property=KillMode=control-group --setenv="PATH=$PATH" --setenv="FIXTURE_DIR=$root" \
    /usr/bin/python3 -I "$root/handoff.py" "$stager" "$revision" || {
    sudo journalctl --no-pager -u "$name-handoff.service" -n 50
    exit 1
}
test "$(cat "$root/observed")" = "$revision"
test -f "$root/privileged-stage/releases/$revision/manifest.json"
test ! -e "$root/privileged-stage/current"
# Exercise only the disposable root-owned release, never a live service.
sudo -n unshare --net -- /usr/bin/python3 -I -B - "$root/privileged-stage" "$revision" "$(id -u)" "$(id -g)" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

prefix, revision, uid, gid = sys.argv[1:]
release = Path(prefix) / "releases" / revision
assert os.geteuid() == 0 and int(uid) > 0 and int(gid) > 0
manifest = release / "manifest.json"
seal = manifest.read_bytes()
record = json.loads(seal)
assert record["revision"] == revision

def verify():
    assert manifest.read_bytes() == seal
    observed = {}
    for path in release.rglob("*"):
        info = path.lstat()
        assert info.st_uid == 0 and not info.st_mode & 0o022 and not path.is_symlink()
        if path.is_dir():
            assert path.name != "__pycache__"
        elif path != manifest:
            assert path.is_file()
            observed[str(path.relative_to(release))] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert observed == record["sha256"]

verify()
for identity in ({}, {"user": int(uid), "group": int(gid), "extra_groups": []}):
    for command in ("--check", "cli", "probe_recovery"):
        result = subprocess.run(["/usr/bin/python3", "-I", str(release / "run.py"), command],
                                cwd="/", env={}, capture_output=True, text=True, timeout=10, **identity)
        verify()
        if command == "probe_recovery":
            assert result.returncode != 0 and "missing_probe_fixture" in result.stderr, result.stderr
        elif command == "cli":
            assert result.returncode == 0 and result.stdout.strip() == str(identity.get("user", 0)), result.stderr
        else:
            assert result.returncode == 0 and "MCP runtime imports OK" in result.stdout, result.stderr
print("Verified sealed imports as root and restricted runner, including failed probe imports.")
PY
flock -n "$root/deploy.lock" true
echo "Verified pinned Ansible playbook and competing lock exclusion under systemd."
sudo tee "/run/systemd/system/$recovery" >/dev/null <<EOF
[Unit]
Description=Isolated CI recovery fixture
ConditionPathExists=$root/runtime/.runtime-transition.json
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
    sudo journalctl --no-pager -u "$worker.service" -u "$recovery" -n 40 >&2 || true
    echo "Missing expected fixture marker: $1" >&2
    return 1
}
start_worker() {
    sudo systemd-run --unit="$worker" --collect --uid="$(id -un)" \
        --property=Type=exec --property=KillMode=control-group \
        --property=RuntimeMaxSec="$1" --property=OnFailure="$recovery" \
        --property="ExecStopPost=+/usr/bin/systemctl start --no-block $recovery" \
        /usr/bin/python3 -I "$root/fixture.py" "$stager" "$root" "$2"
    wait_file "$root/ready"
    if flock -n "$root/deploy.lock" true; then
        echo "Concurrent deployment acquired supervisor lock" >&2
        exit 1
    fi
}
# systemd-run has already exited: local ownership survives its client.
start_worker 45s prepared
sudo systemctl kill --signal=SIGKILL "$worker.service"
wait_file "$root/recovered"
test ! -e "$root/runtime/.runtime-transition.json"
flock -n "$root/deploy.lock" true
# Boot reconciliation shares the same conditioned unit and is idempotent.
sudo systemctl start "$recovery"
test ! -e "$root/runtime/.runtime-transition.json"
# A service runtime timeout must invoke the same failure path.
worker="$name-timeout"
rm -f "$root/ready" "$root/recovered"
start_worker 8s frozen
wait_file "$root/recovered"
test ! -e "$root/runtime/.runtime-transition.json"
flock -n "$root/deploy.lock" true
# A deliberate stop is not necessarily classified as a failed service.
worker="$name-stop"
rm -f "$root/ready" "$root/recovered"
start_worker 45s compatible
sudo systemctl stop "$worker.service"
wait_file "$root/recovered"
test ! -e "$root/runtime/.runtime-transition.json"
flock -n "$root/deploy.lock" true
# Simulate boot with an orphaned verified journal and a committed thaw.
# No failure or stop hook on this worker. Only the conditioned unit runs.
worker="$name-boot"
rm -f "$root/ready" "$root/recovered"
sudo systemd-run --unit="$worker" --collect --uid="$(id -un)" \
    --property=RuntimeMaxSec=45s /usr/bin/python3 -I "$root/fixture.py" "$stager" "$root" verified
wait_file "$root/ready"
sudo systemctl stop "$worker.service"
test -f "$root/runtime/.runtime-transition.json"
sudo systemctl start "$recovery"
wait_file "$root/recovered"
test ! -e "$root/runtime/.runtime-transition.json"
sudo systemctl start "$recovery"
echo "Verified prepared, frozen, compatible and verified recovery with isolated systemd and SQLite."
