"""Local deployment gate; invoked by the root-owned archive installer as executor.

No network, services, privilege escalation, cancellation or replay.
"""
import argparse
from contextlib import contextmanager
import importlib
import fcntl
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


def _composition_binding(jobs, dispatch_root, background_root, broker_state_dir):
    """Independently derive the selected executor's canonical owner scope.

    This is local source integration only, not a new identity or permission.
    Never use caller HOME, a caller-supplied account or another idle ledger
    as evidence for the root-provisioned selected executor.
    """
    from . import node_exec_identity as identity
    from .mcp_deployment_broker import STATE_DIR
    user = identity.selected_user()
    account = identity.validated_account(user)
    identity.require_account(user)
    uid = account.pw_uid
    if (type(uid) is not int or uid<=0 or os.getuid()!=uid or os.geteuid()!=uid):
        raise ValueError("exact selected executor owner required")
    home = Path(account.pw_dir)
    if (not home.is_absolute() or home.resolve(strict=True)!=home or Path.home()!=home
            or not home.is_dir() or home.stat().st_uid!=uid):
        raise ValueError("canonical selected executor home required")
    state = home/".local/share/gway-agent-ops"
    dispatch,background = state/"dispatch",state/"background"
    ledger = identity.state_dir(user)/"jobs.sqlite3"
    broker = Path(STATE_DIR)
    if ((Path(dispatch_root),Path(background_root))!=(dispatch,background)
            or Path(jobs.path)!=ledger
            or (broker_state_dir is not None and Path(broker_state_dir)!=broker)):
        raise ValueError("canonical selected owner state roots required")

    def named(path,*,directory=False):
        if not path.is_absolute() or path.resolve(strict=True)!=path:
            raise ValueError("canonical maintenance resource path required")
        info = path.lstat()
        if (info.st_uid!=uid or info.st_mode&0o077
                or (not stat.S_ISDIR(info.st_mode) if directory else
                    not stat.S_ISREG(info.st_mode) or info.st_nlink!=1)):
            raise ValueError("unsafe selected owner maintenance resource")
        return {"path":str(path),"device":info.st_dev,"inode":info.st_ino}

    # Exact original database identity, not a passing observation of a new
    # database that happens to contain the same token. No transaction is
    # retained across the owner context, only the existing durable gate.
    expected = {"schema":1,"uid":uid,"canonical_roots":True,
                "dispatch_root":named(dispatch,directory=True),
                "background_root":named(background,directory=True),
                "fixed_locks":[named(path) for path in
                   (dispatch/"requests/submission.lock",background/"registry.lock",background/"worker.lock")]}
    ledger_directory = named(ledger.parent,directory=True)
    broker_directory = named(broker,directory=True)
    directories = (expected["dispatch_root"],expected["background_root"],
                   ledger_directory,broker_directory)
    if len({(item["device"],item["inode"]) for item in directories}) != len(directories):
        raise ValueError("selected maintenance roots share an inode")
    return {"owner":expected,"user":user,"ledger":named(ledger),
            "ledger_directory":ledger_directory,"broker_directory":broker_directory}


def _verify_owner_proof(proof, expected):
    required = ("dispatch_gate_held","known_writer_locks_held",
                "dispatch_producer_locks_held","coordination_mailbox_writer_fenced",
                "dispatch_records_terminal","dispatch_exit_evidence_verified",
                "background_covered","cooperating_workspace_writers_covered",
                "known_background_unit_cleanup_verified")
    if (not all(proof.get(key) is True for key in required)
            or proof.get("backup_admitted") is not False
            or not callable(getattr(proof,"recheck",None))):
        raise ValueError("owner dispatch boundary unavailable")
    initial = proof.get("owner_identity")
    current = proof.recheck()
    count = current.get("held_lock_count") if type(current) is dict else None
    if (type(count) is not int or count<3
            or json.dumps(current,sort_keys=True)!=
               json.dumps({**expected,"held_lock_count":count},sort_keys=True)
            or json.dumps(initial,sort_keys=True)!=json.dumps(current,sort_keys=True)):
        raise ValueError("canonical owner binding mismatch")
    return current


class _OwnerScope(dict):
    def __init__(self, fields, recheck):
        super().__init__(fields)
        self._recheck = recheck

    def recheck(self):
        return self._recheck()


@contextmanager
def owner_scope_fixture(token, *, jobs, dispatch_root, background_root, broker_state_dir=None):
    """Verify source composition under the already-owned executor gate.

    Use the trusted selected executor identity and the owner's exact
    canonical roots. Operator and root package locks, if incompatible, must
    already be retained independently by their existing owners. This
    fixture acquires neither and cannot grant backup admission. No
    production caller or new CLI exists.
    """
    binding = _composition_binding(jobs,dispatch_root,background_root,broker_state_dir)
    if not maintenance_scope_status(token,jobs=jobs,broker_state_dir=broker_state_dir)["remote_scope_ready"]:
        raise ValueError("managed Remote scope not ready")
    if _composition_binding(jobs,dispatch_root,background_root,broker_state_dir)!=binding:
        raise ValueError("managed Remote identity changed")
    owner = importlib.import_module("gway_agent_ops.maintenance_boundary")
    with owner.held_owner_boundary(dispatch_root,background_root,
                                   expected_uid=binding["owner"]["uid"]) as proof:
        live = True
        def recheck():
            if not live:
                raise ValueError("composed owner scope is no longer held")
            if _composition_binding(jobs,dispatch_root,background_root,broker_state_dir)!=binding:
                raise ValueError("managed Remote identity changed")
            if not maintenance_scope_status(token,jobs=jobs,broker_state_dir=broker_state_dir)["remote_scope_ready"]:
                raise ValueError("managed Remote scope changed")
            # Recheck both sides after the Remote observation; a passing
            # ledger recheck may not conceal a replaced owner lock/root.
            if _composition_binding(jobs,dispatch_root,background_root,broker_state_dir)!=binding:
                raise ValueError("managed Remote identity changed")
            return _verify_owner_proof(proof,binding["owner"])
        try:
            checked = recheck()
            yield _OwnerScope({"remote_scope_ready":True,"owner_dispatch_scope_held":True,
                   "owner_background_scope_held":True,"known_background_unit_cleanup_verified":True,
                   "canonical_owner_identity_verified":True,"owner_identity":checked,
                   "operator_deploy_lock_held":False,"root_package_lock_held":False,
                   "backup_admitted":False,"external_writer_exclusion_verified":False,
                   "uncovered":["direct_ansible","other_owner_locks","detached_writer_cleanup",
                                "external_writers","customer_activity","active_schema_handoff"]},recheck)
        finally:
            live = False


class OwnerFixturePublicationUncertain(RuntimeError):
    """The disposable pair may be visible; preserve it for reconciliation."""


def _capture_receipt(path):
    return path.with_name(path.name + ".capture.json")


def _staged_identity(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise ValueError("invalid staged owner snapshot or receipt")
    return info


def _artifact_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _verify_captured_pair(owner, path, proof):
    # Use the owner's standalone reconciliation API, not merely a file size
    # comparison or a successful SQLite open. The durable owner receipt is
    # mandatory here even though the owner also supports explicit digests.
    receipt = _capture_receipt(path)
    before = (_staged_identity(path), _staged_identity(receipt))
    if before[0].st_size != proof.get("bytes") or before[1].st_size > 4096:
        raise ValueError("invalid staged owner snapshot or receipt")
    fd = os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _artifact_identity(os.fstat(stream.fileno())) != _artifact_identity(before[1]):
            raise ValueError("owner capture receipt replaced")
        recorded = json.loads(stream.read(4097))
    if recorded != {"version": 1, "sha256": proof.get("sha256"), "bytes": proof.get("bytes")}:
        raise ValueError("owner capture receipt mismatch")
    reconciled = owner.reconcile_snapshot(path, expected_sha256=proof["sha256"])
    if (reconciled.get("single_database_consistent") is not True
            or reconciled.get("standalone_database_verified") is not True
            or reconciled.get("backup_admitted") is not False
            or any(reconciled.get(key) != proof.get(key) for key in
                   ("sha256", "bytes", "schema_version", "open_or_uncertain_transactions"))
            or tuple(map(_artifact_identity, before)) != tuple(map(_artifact_identity,
                   (_staged_identity(path), _staged_identity(receipt))))):
        raise ValueError("owner capture reconciliation failed")
    return tuple(map(_artifact_identity, before))


def _recheck_scope(scope):
    try:
        scope.recheck()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise ValueError("managed Remote/owner scope changed during capture") from exc


def _name_info(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _same_inode(left, right):
    return left is not None and right is not None and (
        left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _require_unused_capture(fd, destination, *, receipt=True):
    suffixes = ("", "-wal", "-shm", "-journal")
    if receipt:
        suffixes += (".capture.json",)
    if any(_name_info(fd, destination.name + suffix) is not None for suffix in suffixes):
        raise FileExistsError("snapshot destination, receipt or sidecar protected")


def capture_owner_schema_fixture(token, *, jobs, storage_root, destination,
                                 dispatch_root, background_root, broker_state_dir=None):
    """Compose the merged CSMS owner contract on disposable state only.

    The owner verifies the canonical cooperating deploy lock, not arbitrary
    cutovers. Keep its DB and durable capture receipt together. Publish the
    intent first and the main file last, no-clobber, under the private
    destination directory lock. Never certify production admission.
    """
    destination = Path(destination)
    parent = destination.parent.lstat()
    if (not destination.is_absolute() or destination.parent.resolve(strict=True) != destination.parent
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise ValueError("private disposable staging required")
    with owner_scope_fixture(token, jobs=jobs, dispatch_root=dispatch_root,
            background_root=background_root, broker_state_dir=broker_state_dir) as scope:
        owner = importlib.import_module("ocpp_csms.evidence.backup")
        fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        database_linked = False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def check_parent():
                actual = destination.parent.lstat()
                if (not _same_inode(actual, parent) or not _same_inode(os.fstat(fd), parent)
                        or actual.st_uid != os.geteuid() or actual.st_mode & 0o077
                        or destination.parent.resolve(strict=True) != destination.parent):
                    raise ValueError("disposable publication directory changed")
            check_parent()
            _require_unused_capture(fd, destination)
            with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".owner-schema-") as tmp:
                candidate = Path(tmp) / "evidence.db"
                proof = owner.snapshot_active_evidence(storage_root, candidate)
                if (not all(proof.get(key) is True for key in (
                        "single_database_consistent", "standalone_database_verified",
                        "canonical_deploy_lock_held_during_capture", "active_schema_rechecked",
                        "canonical_schema_handoff_verified"))
                        or not all(proof.get(key) is False for key in (
                            "active_schema_handoff_verified", "noncooperating_cutover_excluded",
                            "writer_admission_frozen", "backup_admitted"))
                        or proof.get("schema_handoff_authority") != "canonical_owner_deploy_lock"):
                    raise ValueError("owner canonical schema capture proof unavailable")
                identities = _verify_captured_pair(owner, candidate, proof)
                receipt = _capture_receipt(candidate)
                final_receipt = _capture_receipt(destination)
                receipt_info = receipt.lstat()
                receipt_linked = database_linked = False
                try:
                    _recheck_scope(scope)
                    check_parent()
                    _require_unused_capture(fd, destination)
                    if tuple(map(_artifact_identity, (_staged_identity(candidate), _staged_identity(receipt)))) != identities:
                        raise ValueError("verified owner capture changed")
                    os.link(receipt, final_receipt.name, dst_dir_fd=fd, follow_symlinks=False)
                    receipt_linked = True
                    receipt.unlink()
                    os.fsync(fd)
                    # The receipt alone is an unpublished intent. A fresh
                    # owner witness and no collision are required before the
                    # main file becomes visible.
                    _recheck_scope(scope)
                    check_parent()
                    _require_unused_capture(fd, destination, receipt=False)
                    # Linking/unlinking the receipt changes ctime, so
                    # compare its remaining identity and bounded content
                    # again before the database becomes visible.
                    named_receipt = _staged_identity(final_receipt)
                    rfd = os.open(final_receipt.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                    with os.fdopen(rfd, "rb") as stream:
                        if (_artifact_identity(os.fstat(stream.fileno())) != _artifact_identity(named_receipt)
                                or named_receipt.st_size > 4096
                                or json.loads(stream.read(4097)) != {
                                    "version": 1, "sha256": proof["sha256"], "bytes": proof["bytes"]}):
                            raise ValueError("verified owner receipt changed")
                    if (not _same_inode(receipt_info, named_receipt)
                            or _artifact_identity(_staged_identity(candidate)) != identities[0]):
                        raise ValueError("verified owner capture changed")
                    os.link(candidate, destination.name, dst_dir_fd=fd, follow_symlinks=False)
                    database_linked = True
                    candidate.unlink()
                    os.fsync(fd)
                    check_parent()
                    _verify_captured_pair(owner, destination, proof)
                except BaseException as exc:
                    if database_linked:
                        # Do not destroy evidence or claim no publication
                        # following a post-link durability/verification error.
                        raise OwnerFixturePublicationUncertain("disposable capture publication uncertain") from exc
                    if receipt_linked and _same_inode(receipt_info, _name_info(fd, final_receipt.name)):
                        os.unlink(final_receipt.name, dir_fd=fd)
                        os.fsync(fd)
                    raise
            return {**scope, "owner_schema_snapshot": proof,
                    "canonical_schema_handoff_capture_verified": True,
                    "owner_capture_receipt_preserved": True,
                    "external_writer_exclusion_verified": False,
                    "backup_admitted": False, "production_last_good": False}
        except OwnerFixturePublicationUncertain:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            if database_linked:
                # Even failure in disposable staging teardown follows a
                # visible pair; report uncertainty instead of no capture.
                raise OwnerFixturePublicationUncertain("disposable capture publication uncertain") from exc
            raise
        finally:
            os.close(fd)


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
