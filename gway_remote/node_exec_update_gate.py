"""Local deployment gate; invoked by the root-owned archive installer as executor.

No network, services, privilege escalation, cancellation or replay.
"""
import argparse
from contextlib import contextmanager
import importlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import subprocess

from . import node_exec_worker as w

# Literal manifest read by the archive installer without executing target code.
# Higher revisions must retain all earlier guarantees.
GATE_CAPABILITY_VERSION = 4
GATE_RUNTIME_BUDGETS = (60, 300, 900)


def units_drained():
    """Verify both manager state and kernel population, including legacy jobs."""
    w._cgroup_identity()
    env = w.user_manager_env()
    p = subprocess.run(["systemctl", "--user", "list-units", "--all",
                        "--no-legend", "--plain", "--no-pager",
                        "--state=active,activating,deactivating,reloading,maintenance",
                        "gway-exec-*.service"], env=env, capture_output=True,
                       text=True, check=True, timeout=5)
    if p.stdout.strip():
        return False
    uid = os.geteuid()
    root = w.CGROUP_ROOT / "user.slice" / ("user-%d.slice" % uid) / ("user@%d.service" % uid)
    if not root.is_dir():
        raise RuntimeError("executor manager cgroup unavailable")
    def fail(exc):
        raise exc
    for index, (folder, dirs, _) in enumerate(os.walk(root, onerror=fail)):
        if index >= 2048:
            raise RuntimeError("executor cgroup scan bound exceeded")
        if re.fullmatch(r"gway-exec-[0-9a-f]{32}\.service", Path(folder).name):
            try:
                values = (Path(folder) / "cgroup.events").read_text().splitlines()
            except FileNotFoundError:
                # Directory disappeared; do not infer emptiness from missing
                # events alone if the directory still exists.
                if Path(folder).exists():
                    raise
                dirs[:] = []
                continue
            if [line for line in values if line.startswith("populated ")] != ["populated 0"]:
                return False
            dirs[:] = []
    return True


def legacy_dispatchers_drained():
    """Legacy detached processes lack a managed-unit binding.

    Check the known broker/protocol entrypoints as the selected executor;
    do not expose command lines or infer termination from a receipt alone.
    This is meaningful only while ingress is independently frozen.
    """
    p = subprocess.run(["ps", "-u", str(os.geteuid()), "-o", "args="],
                       capture_output=True, text=True, check=True, timeout=5)
    for line in p.stdout.splitlines():
        if ("gway_remote.node_exec_protocol" in line
                or "gway_remote.mcp_deployment_broker" in line
                or "broker-deploy.sh" in line):
            return False
    return True


def deployments_drained():
    from .mcp_deployment_broker import deployments_drained as drain
    return drain() and legacy_dispatchers_drained()


def maintenance_scope_status(token, *, jobs, broker_state_dir=None):
    """Observe existing local Remote producers while the exact gate is held.

    This is a partial source-level contract, not a live backup entrypoint.
    No gate acquisition, cleanup, service stop, thaw or other effects here.
    """
    from .mcp_deployment_broker import maintenance_broker_idle, STATE_DIR
    checks = {"ledger": False, "executor_units": False,
              "typed_broker": False, "legacy_dispatchers": False}
    try:
        checks["ledger"] = jobs.maintenance_gate_idle(token)
        if checks["ledger"]:
            checks["executor_units"] = units_drained() is True
            checks["typed_broker"] = maintenance_broker_idle(
                token, jobs=jobs, state_dir=STATE_DIR if broker_state_dir is None else broker_state_dir) is True
            checks["legacy_dispatchers"] = legacy_dispatchers_drained() is True
            checks["ledger"] = jobs.maintenance_gate_idle(token)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
        # An unavailable observation is not evidence of inactivity.
        checks["ledger"] = False
    return {"remote_scope_ready": all(checks.values()), "checks": checks,
            "backup_admitted": False,
            "uncovered": ["direct_installers", "external_local_work", "customer_activity"]}


@contextmanager
def owner_scope_fixture(token, *, jobs, dispatch_root, background_root, broker_state_dir=None):
    """Compose the candidate same-owner dispatch boundary with Remote's gate.

    Source-level integration only. A future authorized supervisor must verify
    package provenance, owner/root identity, lock ordering and all other
    writers. Never import from an operator-supplied checkout or execute work.
    CSMS snapshot consistency is a data guarantee, not admission; do not
    count it as customer quiescence. No production caller or new CLI exists.
    """
    result = maintenance_scope_status(token,jobs=jobs,broker_state_dir=broker_state_dir)
    if not result["remote_scope_ready"]:
        raise ValueError("managed Remote scope not ready")
    owner = importlib.import_module("gway_agent_ops.maintenance_boundary")
    with owner.held_owner_boundary(dispatch_root, background_root) as proof:
        if not all(proof.get(key) is True for key in (
                "dispatch_gate_held","known_writer_locks_held","dispatch_records_terminal",
                "background_covered","cooperating_workspace_writers_covered",
                "known_background_unit_cleanup_verified")):
            raise ValueError("owner dispatch boundary unavailable")
        if not maintenance_scope_status(token,jobs=jobs,broker_state_dir=broker_state_dir)["remote_scope_ready"]:
            raise ValueError("managed Remote scope changed")
        yield {"remote_scope_ready":True,"owner_dispatch_scope_held":True,"owner_background_scope_held":True,
               "known_background_unit_cleanup_verified":True,
               "backup_admitted":False,"external_writer_exclusion_verified":False,
               "uncovered":["direct_ansible","other_owner_locks","detached_writer_cleanup",
                            "external_writers","customer_activity","active_schema_handoff"]}


def capture_owner_schema_fixture(token, *, jobs, storage_root, destination,
                                 dispatch_root, background_root, broker_state_dir=None):
    """Source-level composition; never grants production admission.

    Only the exact owner API can establish canonical schema handoff coverage.
    Uncooperative cutovers, non-CSMS writers and external processes remain
    outside this proof. Staging is disposable; no publication to last-good.
    """
    destination = Path(destination)
    parent = destination.parent.lstat()
    if (not destination.is_absolute() or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise ValueError("private disposable staging required")
    if os.path.lexists(destination):
        raise FileExistsError("snapshot destination protected")
    with owner_scope_fixture(token,jobs=jobs,dispatch_root=dispatch_root,
            background_root=background_root,broker_state_dir=broker_state_dir) as scope:
        owner = importlib.import_module("ocpp_csms.evidence.backup")
        # Never expose the candidate at the requested destination until all
        # cooperating owner observations have been rechecked.
        with tempfile.TemporaryDirectory(dir=destination.parent,prefix=".owner-schema-") as tmp:
            candidate = Path(tmp)/"evidence.db"
            proof = owner.snapshot_active_evidence(storage_root,candidate)
            if not all(proof.get(key) is True for key in (
                    "single_database_consistent","canonical_deploy_lock_held_during_capture",
                    "active_schema_rechecked","active_schema_handoff_verified")):
                raise ValueError("owner schema capture proof unavailable")
            if not maintenance_scope_status(token,jobs=jobs,broker_state_dir=broker_state_dir)["remote_scope_ready"]:
                raise ValueError("managed Remote scope changed during capture")
            info=candidate.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                    or info.st_nlink!=1 or info.st_mode&0o077
                    or info.st_size!=proof.get("bytes")):
                raise ValueError("invalid staged owner snapshot")
            if any(os.path.lexists(str(destination)+suffix) for suffix in ("-wal","-shm","-journal")):
                raise ValueError("unsafe snapshot destination sidecar")
            os.link(candidate,destination,follow_symlinks=False)
            candidate.unlink()
            fd=os.open(destination.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return {**scope,"owner_schema_snapshot":proof,
                "canonical_schema_handoff_capture_verified":True,
                "external_writer_exclusion_verified":False,
                "backup_admitted":False,"production_last_good":False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("freeze", "drain", "thaw", "status", "profile-status"))
    parser.add_argument("token", nargs="?")
    args = parser.parse_args()
    w.require_account()
    jobs = w.Jobs()
    if args.operation == "status":
        with jobs.connection() as db:
            frozen = db.execute("SELECT 1 FROM job_admission_gate").fetchone() is not None
        print(json.dumps({"frozen": frozen}))
        return
    if args.operation == "profile-status":
        print(json.dumps(jobs.profile_transition_status(args.token)))
        return
    if args.operation == "freeze":
        jobs.freeze_admission(args.token)
    elif args.operation == "drain":
        # Admission is already frozen. Snapshot the maximum reserved budget
        # before reconciliation can remove completed work from that snapshot.
        budget = jobs.drain_budget()
        report = jobs.drain_step(args.token)
        report["budget_seconds"] = budget
        report["ready"] = report["ready"] and units_drained() and deployments_drained()
        print(json.dumps(report))
        return
    elif args.operation == "thaw":
        if not units_drained() or not deployments_drained():
            raise RuntimeError("executor units not drained")
        jobs.thaw_admission(args.token)
    print(json.dumps({"ok": True}))


if __name__ == "__main__":
    main()
