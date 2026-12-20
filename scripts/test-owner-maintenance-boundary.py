"""Source-owner boundary integration on disposable state only.

No AgentOps CLI, dispatch, process launch, service or installed node access.
Both owner modules come from explicit reviewed Git revisions in CI.
"""
from contextlib import ExitStack
import fcntl
import json
import os
import pwd
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote.node_exec_worker import Jobs
from gway_remote import node_exec_update_gate as gate
from gway_agent_ops import background, workspace_access, capacity, dispatch as owner_dispatch, coordination
from gway_agent_ops import maintenance_boundary as owner_boundary
from gway_remote import node_exec_identity, mcp_deployment_broker
from ocpp_csms.evidence import backup as csms_backup
from ocpp_csms.evidence.store import EventStore


def main():
    assert os.geteuid()!=0 and {name for _,name in socket.if_nameindex()}=={"lo"}
    with tempfile.TemporaryDirectory(prefix="owner-boundary-") as tmp:
        root=Path(tmp)
        uid=os.getuid()
        real=pwd.getpwuid(uid)
        home=root/"home"
        canonical=home/".local/share/gway-agent-ops"
        dispatch=canonical/"dispatch"
        tasks=canonical/"background"
        broker=root/"broker"
        ledger_root=root/"executor"
        for folder in (dispatch,tasks,broker,ledger_root):
            folder.mkdir(mode=0o700,parents=True)
        (dispatch/"requests").mkdir(mode=0o700)
        for path in (dispatch/"requests/submission.lock",tasks/"registry.lock",tasks/"worker.lock"):
            path.touch(mode=0o600)
        jobs=Jobs(ledger_root/"jobs.sqlite3",max_active=1)
        token="b"*32
        assert jobs.try_freeze_idle_for_maintenance(token)
        # Supply a disposable canonical account home and state-root
        # selectors. The selected UID remains the actual unprivileged test
        # process UID; the SQLite gate and owner descriptors are real.
        # No installed identity/config, services or filesystem are accessed.
        account=SimpleNamespace(pw_uid=uid,pw_name=real.pw_name,pw_dir=str(home))
        with ExitStack() as fixture:
            for target,name,value in (
                    (node_exec_identity,"selected_user",real.pw_name),
                    (node_exec_identity,"validated_account",account),
                    (node_exec_identity,"state_dir",ledger_root),
                    (owner_boundary.pwd,"getpwuid",account),
                    (Path,"home",home),
                    (coordination,"load_config",None),
                    (gate,"units_drained",True),
                    (gate,"legacy_dispatchers_drained",True)):
                fixture.enter_context(patch.object(target,name,return_value=value))
            for target,name,value in (
                    (mcp_deployment_broker,"STATE_DIR",broker),
                    (owner_dispatch,"DEFAULT_STATE",dispatch),
                    (background,"STATE",tasks)):
                fixture.enter_context(patch.object(target,name,value))
            try:
                with gate.owner_scope_fixture(token,jobs=jobs,dispatch_root=root,
                        background_root=tasks,broker_state_dir=broker):
                    raise AssertionError("noncanonical root admitted")
            except ValueError as exc:
                assert "canonical selected owner state roots" in str(exc)
            assert jobs.maintenance_gate_idle(token)
            with gate.owner_scope_fixture(token,jobs=jobs,dispatch_root=dispatch,
                    background_root=tasks,broker_state_dir=broker) as proof:
                assert proof["owner_background_scope_held"]
                assert proof["canonical_owner_identity_verified"]
                assert not proof["backup_admitted"]
                assert not proof["operator_deploy_lock_held"] and not proof["root_package_lock_held"]
                binding=proof.recheck()
                assert binding==proof["owner_identity"] and binding["uid"]==uid
                assert binding["canonical_roots"] is True
                for held,item in zip((dispatch/"requests/submission.lock",tasks/"registry.lock",tasks/"worker.lock"),
                                     binding["fixed_locks"]):
                    info=held.stat()
                    assert item=={"path":str(held),"device":info.st_dev,"inode":info.st_ino}

                # Existing cooperative entrypoints must not cross the
                # boundary. Do not execute a command or worker.
                try:
                    with workspace_access.writer("arthexis/fixture",actor="terminal",root=dispatch):
                        raise AssertionError("workspace writer crossed held admission")
                except BlockingIOError:
                    pass
                for path in (tasks/"registry.lock",tasks/"worker.lock"):
                    try:
                        with background._lock(path,nonblocking=True):
                            raise AssertionError("background writer crossed held admission")
                    except BlockingIOError:
                        pass
                assert jobs.maintenance_gate_idle(token)
            try:
                proof.recheck()
                raise AssertionError("expired composed proof reused")
            except ValueError as exc:
                assert "no longer held" in str(exc)
            # Owner contexts released original descriptors; Remote gate
            # is still owned and only the fixture owner may thaw it.
            with background._lock(tasks/"registry.lock",nonblocking=True):
                pass
            assert jobs.maintenance_gate_idle(token)
            # An orphan record with no boot/start identity cannot be
            # reconciled just because its wrapper PID no longer exists.
            writers=dispatch/"workspace-writers"
            writers.mkdir(exist_ok=True,mode=0o700)
            orphan=writers/(capacity.repo_lock(dispatch,"arthexis/fixture").stem+".json")
            orphan.write_text(json.dumps({"schema":1,"repository":"arthexis/fixture",
                                          "actor":"terminal","pid":123}))
            orphan.chmod(0o600)
            original=orphan.read_bytes()
            try:
                with gate.owner_scope_fixture(token,jobs=jobs,dispatch_root=dispatch,
                        background_root=tasks,broker_state_dir=broker):
                    raise AssertionError("orphan writer incorrectly admitted")
            except ValueError as exc:
                assert "legacy_identity_unproven" in str(exc)
            assert orphan.read_bytes()==original
            try:
                with workspace_access.writer("arthexis/fixture",actor="terminal",root=dispatch):
                    raise AssertionError("orphan record overwritten by a new writer")
            except ValueError as exc:
                assert "workspace_writer_reconciliation_required" in str(exc)
            assert orphan.read_bytes()==original
            # Fixture teardown only; never remove real writer evidence.
            orphan.unlink()
            storage=root/"storage"
            active=storage/"schemas"/str(csms_backup.CURRENT_SCHEMA_VERSION)
            store=EventStore(active)
            stage=root/"snapshots"
            stage.mkdir(mode=0o700)
            lock=root/"csms-deploy.lock"
            lock.touch(mode=0o600)
            def live(**kwargs):
                for held in (dispatch/"requests/submission.lock",tasks/"registry.lock",lock):
                    with held.open("r+") as stream:
                        try:
                            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        except BlockingIOError:
                            pass
                        else:
                            raise AssertionError("owner lock not held during schema capture")
                return store.data_dir
            with patch.object(csms_backup,"_owner_deploy_lock",return_value=lock), patch.object(
                    csms_backup,"active_storage",side_effect=live):
                result=gate.capture_owner_schema_fixture(token,jobs=jobs,storage_root=storage,
                    destination=stage/"evidence.db",dispatch_root=dispatch,background_root=tasks,
                    broker_state_dir=broker)
            assert result["canonical_schema_handoff_capture_verified"]
            assert result["owner_schema_snapshot"]["single_database_consistent"]
            assert result["owner_schema_snapshot"]["canonical_schema_handoff_verified"]
            assert not result["owner_schema_snapshot"]["active_schema_handoff_verified"]
            assert not result["owner_schema_snapshot"]["noncooperating_cutover_excluded"]
            assert result["owner_capture_receipt_preserved"]
            published = stage/"evidence.db"
            receipt = stage/"evidence.db.capture.json"
            capture = json.loads(receipt.read_text())
            assert capture["sha256"] == result["owner_schema_snapshot"]["sha256"]
            assert capture["bytes"] == published.stat().st_size
            assert csms_backup.reconcile_snapshot(published)["standalone_database_verified"]
            # Existing receipt or sidecar is never overwritten or removed.
            for suffix in (".capture.json", "-wal"):
                conflict = stage/("conflict.db" + suffix)
                conflict.write_bytes(b"existing evidence")
                try:
                    gate.capture_owner_schema_fixture(token,jobs=jobs,storage_root=storage,
                        destination=stage/"conflict.db",dispatch_root=dispatch,background_root=tasks,
                        broker_state_dir=broker)
                    raise AssertionError("protected capture collision admitted")
                except FileExistsError:
                    pass
                assert conflict.read_bytes() == b"existing evidence"
                assert not (stage/"conflict.db").exists()
                conflict.unlink()
            assert not result["backup_admitted"] and not result["production_last_good"]
            assert (stage/"evidence.db").is_file()
            assert jobs.maintenance_gate_idle(token)
            # A raw replacement can bypass advisory flocks, but cannot
            # publish a candidate under the old owner/root binding.
            original=dispatch/"requests/submission.lock"
            parked=original.with_suffix(".original")
            real_snapshot=csms_backup.snapshot_active_evidence
            def replace_after_capture(*args,**kwargs):
                captured=real_snapshot(*args,**kwargs)
                original.rename(parked)
                original.touch(mode=0o600)
                return captured
            try:
                with patch.object(csms_backup,"_owner_deploy_lock",return_value=lock), patch.object(
                        csms_backup,"active_storage",side_effect=live), patch.object(
                        csms_backup,"snapshot_active_evidence",side_effect=replace_after_capture):
                    try:
                        gate.capture_owner_schema_fixture(token,jobs=jobs,storage_root=storage,
                            destination=stage/"rejected.db",dispatch_root=dispatch,background_root=tasks,
                            broker_state_dir=broker)
                        raise AssertionError("snapshot published after owner inode change")
                    except ValueError as exc:
                        assert "scope changed during capture" in str(exc)
                assert not (stage/"rejected.db").exists()
                assert not (stage/"rejected.db.capture.json").exists()
            finally:
                if parked.exists():
                    original.unlink()
                    parked.rename(original)
            assert jobs.maintenance_gate_idle(token)
            jobs.thaw_admission(token)
        print("Exact owner modules: real Remote gate, workspace/background exclusion and CSMS schema capture passed")


if __name__=="__main__":
    main()
