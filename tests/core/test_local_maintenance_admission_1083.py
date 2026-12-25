"""Existing executor gate is reused; tests never touch installed state."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace
import json
import hashlib
import fcntl
import os
import pwd
import tempfile
import threading
import unittest
from unittest.mock import patch

from gway_remote.node_exec_worker import Jobs
from gway_remote import node_exec_update_gate as gate
from gway_remote.mcp_deployment_broker import _admission, maintenance_broker_idle


class MaintenanceAdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "jobs.sqlite3"
        self.jobs = Jobs(self.path, max_active=1)
        with self.jobs.connection():
            pass

    def insert(self, state):
        with self.jobs.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                       ("a"*32, "fixture", "fixture", state, "2026-12-16T00:00:00Z"))

    def test_gate_blocks_existing_executor_and_broker(self):
        token = "b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "admission closed"):
            self.insert("queued")
        with self.assertRaises(PermissionError):
            with _admission(self.jobs):
                self.fail("broker admitted")
        reopened = Jobs(self.path, max_active=1)
        self.assertFalse(reopened.try_freeze_idle_for_maintenance(token))
        self.assertFalse(reopened.try_freeze_idle_for_maintenance("c"*32))
        with self.assertRaises(RuntimeError):
            reopened.thaw_admission("c"*32)
        reopened.thaw_admission(token)
        self.insert("queued")

    def test_busy_never_freezes(self):
        for state in ("queued", "running"):
            with self.subTest(state=state):
                self.insert(state)
                self.assertFalse(self.jobs.try_freeze_idle_for_maintenance("b"*32))
                with self.jobs.connection() as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM job_admission_gate").fetchone())
                    db.execute("DELETE FROM jobs")

    def test_cleanup_and_unknown_compacted_receipt(self):
        with self.jobs.connection() as db:
            db.execute("INSERT INTO job_cleanup(id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       ("a"*32,"fixture","boot","ns"))
        self.assertFalse(self.jobs.try_freeze_idle_for_maintenance("b"*32))
        with self.jobs.connection() as db:
            db.execute("DELETE FROM job_cleanup")
            db.execute("INSERT INTO job_tombstones VALUES (?,?,?,?)", ("a"*32,"fixture","0"*64,"unknown"))
        with patch.object(gate, "units_drained", return_value=False):
            self.assertFalse(self.jobs.try_freeze_idle_for_maintenance("b"*32))
        with patch.object(gate, "units_drained", return_value=True), patch.object(
                gate, "legacy_dispatchers_drained", return_value=True):
            self.assertTrue(self.jobs.try_freeze_idle_for_maintenance("b"*32))
            self.assertTrue(self.jobs.maintenance_gate_idle("b"*32))
            with self.jobs.connection() as db:
                self.assertEqual(db.execute("SELECT status FROM job_tombstones").fetchone()[0], "unknown")
            self.jobs.thaw_admission("b"*32)

    def test_unknown_live_history_needs_fresh_kernel_and_legacy_drain(self):
        self.insert("unknown")
        token = "b"*32
        for units, legacy in ((False, True), (True, False)):
            with patch.object(gate, "units_drained", return_value=units), patch.object(
                    gate, "legacy_dispatchers_drained", return_value=legacy):
                self.assertFalse(self.jobs.try_freeze_idle_for_maintenance(token))
        with patch.object(gate, "units_drained", side_effect=OSError("unavailable")):
            self.assertFalse(self.jobs.try_freeze_idle_for_maintenance(token))
        with patch.object(gate, "units_drained", return_value=True), patch.object(
                gate, "legacy_dispatchers_drained", return_value=True):
            self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
            self.assertTrue(self.jobs.maintenance_gate_idle(token))
            with patch.object(gate, "units_drained", return_value=False):
                self.assertFalse(self.jobs.maintenance_gate_idle(token))
            with self.jobs.connection() as db:
                self.assertEqual(db.execute("SELECT status FROM jobs").fetchone()[0], "unknown")
            self.jobs.thaw_admission(token)

    def test_unknown_with_cleanup_or_nonterminal_never_claims_even_if_drained(self):
        self.insert("unknown")
        token = "b"*32
        with patch.object(gate, "units_drained", return_value=True), patch.object(
                gate, "legacy_dispatchers_drained", return_value=True):
            with self.jobs.connection() as db:
                db.execute("INSERT INTO job_cleanup(id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                           ("a"*32,"fixture","boot","ns"))
            self.assertFalse(self.jobs.try_freeze_idle_for_maintenance(token))
            with self.jobs.connection() as db:
                db.execute("DELETE FROM job_cleanup")
                db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                           ("d"*32, "fixture", "fixture", "queued", "2026-12-16T00:00:00Z"))
            self.assertFalse(self.jobs.try_freeze_idle_for_maintenance(token))

    def test_concurrent_claim(self):
        barrier = threading.Barrier(2)
        def claim(token):
            barrier.wait()
            return Jobs(self.path,max_active=1).try_freeze_idle_for_maintenance(token)
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(claim, ["b"*32,"c"*32]))
        self.assertEqual(sum(result),1)

    def test_legacy_gate_not_taken_over(self):
        self.jobs.freeze_admission("b"*32)
        self.assertFalse(self.jobs.try_freeze_idle_for_maintenance("c"*32))

    def test_broker_observation_requires_owned_gate_and_clean_receipts(self):
        state = self.path.parent / "broker"
        state.mkdir(mode=0o700)
        token = "b"*32
        self.assertFalse(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        self.assertTrue(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))
        self.assertFalse(maintenance_broker_idle("c"*32,jobs=self.jobs,state_dir=state))
        path = state / ("request-" + "a"*32 + ".json")
        for value in ("accepted","running","uncertain","failed","succeeded"):
            row = {"request_id":"a"*32,"state":value}
            path.write_text(json.dumps(row))
            path.chmod(0o600)
            before = path.read_bytes()
            self.assertFalse(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))
            self.assertEqual(path.read_bytes(),before)
        row["cleanup_verified"] = True
        path.write_text(json.dumps(row))
        self.assertTrue(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))
        (state / "pending-cleanup.json").touch()
        self.assertFalse(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))

    def test_broker_active_lock_blocks(self):
        state = self.path.parent / "broker"
        state.mkdir(mode=0o700)
        token = "b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        path = state / ".managed-provider.lock"
        fd = os.open(path,os.O_CREAT | os.O_RDWR,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))
        finally:
            os.close(fd)
        self.assertTrue(maintenance_broker_idle(token,jobs=self.jobs,state_dir=state))

    def test_managed_scope_never_claims_global_backup_admission(self):
        state = self.path.parent / "broker"
        state.mkdir(mode=0o700)
        token = "b"*32
        with patch.object(gate, "units_drained", return_value=True), patch.object(
                gate, "legacy_dispatchers_drained", return_value=True):
            self.assertFalse(gate.maintenance_scope_status(token,jobs=self.jobs,
                             broker_state_dir=state)["remote_scope_ready"])
            self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
            result = gate.maintenance_scope_status(token,jobs=self.jobs,broker_state_dir=state)
            self.assertTrue(result["remote_scope_ready"])
            self.assertFalse(result["backup_admitted"])
            self.assertIn("customer_activity",result["uncovered"])
        with patch.object(gate,"units_drained",side_effect=OSError("fixture unavailable")):
            self.assertFalse(gate.maintenance_scope_status(token,jobs=self.jobs,
                             broker_state_dir=state)["remote_scope_ready"])
        self.assertTrue(self.jobs.maintenance_gate_idle(token))

    def test_gate_recheck_rejects_unresolved_legacy_cleanup(self):
        token = "b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        self.assertTrue(self.jobs.maintenance_gate_idle(token))
        self.assertFalse(self.jobs.maintenance_gate_idle("c"*32))
        with self.jobs.connection() as db:
            db.execute("INSERT INTO job_cleanup(id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       ("a"*32,"fixture","boot","ns"))
        self.assertFalse(self.jobs.maintenance_gate_idle(token))

    @contextmanager
    def canonical_owner_fixture(self):
        from gway_remote import node_exec_identity, mcp_deployment_broker
        uid=os.getuid()
        if uid==0:
            self.skipTest("selected canonical executor must be unprivileged")
        real=pwd.getpwuid(uid)
        home=self.path.parent/"home"
        state=home/".local/share/gway-agent-ops"
        dispatch,background=state/"dispatch",state/"background"
        broker=self.path.parent/"owner-broker"
        for folder in (dispatch,background,broker,dispatch/"requests"):
            folder.mkdir(mode=0o700,parents=True)
        for lock in (dispatch/"requests/submission.lock",background/"registry.lock",background/"worker.lock"):
            lock.touch(mode=0o600)
        account=SimpleNamespace(pw_uid=uid,pw_name=real.pw_name,pw_dir=str(home))
        def named(path):
            info=path.stat()
            return {"path":str(path),"device":info.st_dev,"inode":info.st_ino}
        binding={"schema":1,"uid":uid,"canonical_roots":True,
                 "dispatch_root":named(dispatch),"background_root":named(background),
                 "fixed_locks":[named(dispatch/"requests/submission.lock"),named(background/"registry.lock"),
                                named(background/"worker.lock")],"held_lock_count":3}
        with patch.object(node_exec_identity,"selected_user",return_value=real.pw_name), patch.object(
                node_exec_identity,"validated_account",return_value=account), patch.object(
                node_exec_identity,"state_dir",return_value=self.path.parent), patch.object(
                mcp_deployment_broker,"STATE_DIR",broker), patch.object(Path,"home",return_value=home):
            yield dispatch,background,broker,binding

    def synthetic_owner(self,dispatch,background,binding,held):
        @contextmanager
        def owner(root,background_root,*,expected_uid):
            self.assertEqual((root,background_root,expected_uid),(dispatch,background,os.getuid()))
            held.append(root)
            class Proof(dict):
                def recheck(self):
                    if not held:
                        raise ValueError("fixture proof expired")
                    return binding
            try:
                yield Proof({"dispatch_gate_held":True,"known_writer_locks_held":True,
                       "dispatch_producer_locks_held":True,"coordination_mailbox_writer_fenced":True,
                       "dispatch_records_terminal":True,"dispatch_exit_evidence_verified":True,
                       "background_covered":True,"cooperating_workspace_writers_covered":True,
                       "known_background_unit_cleanup_verified":True,
                       "owner_identity":binding,"backup_admitted":False})
            finally:
                held.clear()
        return owner

    def test_owner_boundary_is_retained_and_never_admits_backup(self):
        held=[]
        token="b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"units_drained",return_value=True), patch.object(
                gate,"legacy_dispatchers_drained",return_value=True), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(
                    held_owner_boundary=self.synthetic_owner(d,b,binding,held))):
            with gate.owner_scope_fixture(token,jobs=self.jobs,dispatch_root=d,background_root=b,
                                          broker_state_dir=broker) as report:
                self.assertEqual(held,[d])
                self.assertTrue(report["owner_dispatch_scope_held"])
                self.assertTrue(report["owner_background_scope_held"])
                self.assertTrue(report["canonical_owner_identity_verified"])
                self.assertEqual(report.recheck(),binding)
                self.assertFalse(report["backup_admitted"])
                self.assertFalse(report["operator_deploy_lock_held"])
                self.assertFalse(report["root_package_lock_held"])
                self.assertIn("customer_activity",report["uncovered"])
            self.assertEqual(held,[])
            with self.assertRaisesRegex(ValueError,"no longer held"):
                report.recheck()
            self.assertTrue(self.jobs.maintenance_gate_idle(token))

    def test_owner_scope_change_defers_and_releases_fixture_context(self):
        held=[]
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance("b"*32))
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"maintenance_scope_status",side_effect=[
                {"remote_scope_ready":True},{"remote_scope_ready":False}]), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(
                    held_owner_boundary=self.synthetic_owner(d,b,binding,held))):
            with self.assertRaisesRegex(ValueError,"managed Remote scope changed"):
                with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=d,
                                              background_root=b,broker_state_dir=broker):
                    self.fail("scope changed")
        self.assertEqual(held,[])

    def test_wrong_owner_roots_or_ledger_fail_before_scope_observation(self):
        from gway_remote import node_exec_identity
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"maintenance_scope_status") as status, patch.object(
                gate.importlib,"import_module") as imported:
            wrong=self.path.parent/"alternate"
            wrong.mkdir(mode=0o700)
            alternate_jobs=Jobs(wrong/"jobs.sqlite3",max_active=1)
            for jobs,dispatch,background,broker_dir in (
                    (self.jobs,wrong,b,broker),(self.jobs,d,wrong,broker),
                    (alternate_jobs,d,b,broker),(self.jobs,d,b,wrong)):
                with self.subTest(dispatch=dispatch,background=background,broker=broker_dir), self.assertRaisesRegex(
                        ValueError,"canonical selected owner state roots"):
                    with gate.owner_scope_fixture("b"*32,jobs=jobs,dispatch_root=dispatch,
                                                  background_root=background,broker_state_dir=broker_dir):
                        self.fail("alternate owner scope admitted")
            with patch.object(Path,"home",return_value=wrong), self.assertRaisesRegex(
                    ValueError,"canonical selected executor home"):
                with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=d,background_root=b,
                                              broker_state_dir=broker):
                    self.fail("alternate HOME admitted")
            account=SimpleNamespace(pw_uid=binding["uid"]+1,pw_dir=str(Path.home()))
            with patch.object(node_exec_identity,"validated_account",return_value=account), self.assertRaisesRegex(
                    ValueError,"exact selected executor owner"):
                with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=d,background_root=b,
                                              broker_state_dir=broker):
                    self.fail("wrong UID admitted")
            status.assert_not_called()
            imported.assert_not_called()

    def test_owner_binding_rejects_stale_inode_or_noncanonical_fixture_proof(self):
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance("b"*32))
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"units_drained",return_value=True), patch.object(gate,"legacy_dispatchers_drained",return_value=True):
            for wrong in ({**binding,"canonical_roots":False},
                          {**binding,"uid":binding["uid"]+1},
                          {**binding,"dispatch_root":{**binding["dispatch_root"],"inode":0}},
                          {**binding,"fixed_locks":[{**binding["fixed_locks"][0],"inode":0},*binding["fixed_locks"][1:]]}):
                held=[]
                with self.subTest(wrong=wrong), patch.object(gate.importlib,"import_module",
                        return_value=SimpleNamespace(held_owner_boundary=self.synthetic_owner(d,b,wrong,held))):
                    with self.assertRaisesRegex(ValueError,"canonical owner binding mismatch"):
                        with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=d,
                                                      background_root=b,broker_state_dir=broker):
                            self.fail("stale owner binding admitted")
                    self.assertEqual(held,[])
            @contextmanager
            def legacy(*args,**kwargs):
                yield {"dispatch_gate_held":True,"known_writer_locks_held":True,
                       "dispatch_producer_locks_held":True,"coordination_mailbox_writer_fenced":True,
                       "dispatch_records_terminal":True,"dispatch_exit_evidence_verified":True,
                       "background_covered":True,"cooperating_workspace_writers_covered":True,
                       "known_background_unit_cleanup_verified":True,"backup_admitted":False}
            with patch.object(gate.importlib,"import_module",return_value=SimpleNamespace(held_owner_boundary=legacy)):
                with self.assertRaisesRegex(ValueError,"owner dispatch boundary unavailable"):
                    with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=d,
                                                  background_root=b,broker_state_dir=broker):
                        self.fail("legacy boolean proof admitted")

    def test_scope_recheck_rejects_replaced_ledger_without_observing_it(self):
        held=[]
        token="b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"units_drained",return_value=True), patch.object(
                gate,"legacy_dispatchers_drained",return_value=True), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(
                    held_owner_boundary=self.synthetic_owner(d,b,binding,held))):
            with gate.owner_scope_fixture(token,jobs=self.jobs,dispatch_root=d,background_root=b,
                                          broker_state_dir=broker) as scope:
                original=self.path.with_suffix(".original")
                self.path.rename(original)
                self.path.write_bytes(b"not the accepted ledger")
                self.path.chmod(0o600)
                with patch.object(gate,"maintenance_scope_status") as status, self.assertRaisesRegex(
                        ValueError,"managed Remote identity changed"):
                    scope.recheck()
                status.assert_not_called()
                self.path.unlink()
                original.rename(self.path)
            self.assertTrue(self.jobs.maintenance_gate_idle(token))

    @contextmanager
    def capture_fixture(self, *, fail_recheck=None, proof_update=None, owner_failure=False):
        parent = self.path.parent / "private-stage"
        parent.mkdir(mode=0o700)
        dst = parent / "evidence.db"
        proof = {"bytes": 7, "sha256": hashlib.sha256(b"fixture").hexdigest(),
                 "schema_version": 1, "open_or_uncertain_transactions": 0,
                 "single_database_consistent": True, "standalone_database_verified": True,
                 "canonical_deploy_lock_held_during_capture": True,
                 "active_schema_rechecked": True, "canonical_schema_handoff_verified": True,
                 "active_schema_handoff_verified": False, "noncooperating_cutover_excluded": False,
                 "schema_handoff_authority": "canonical_owner_deploy_lock",
                 "writer_admission_frozen": False, "backup_admitted": False}
        proof.update(proof_update or {})
        class Scope(dict):
            count = 0
            def recheck(self):
                self.count += 1
                if self.count == fail_recheck:
                    raise ValueError("fixture gate changed")
        @contextmanager
        def scope(*args, **kwargs):
            yield Scope({"remote_scope_ready": True, "backup_admitted": False})
        def snapshot(storage, path):
            path.write_bytes(b"fixture")
            path.chmod(0o600)
            receipt = gate._capture_receipt(path)
            receipt.write_text(json.dumps({"version": 1, "bytes": 7, "sha256": proof["sha256"]}))
            receipt.chmod(0o600)
            if owner_failure:
                raise OSError("owner publication uncertain")
            return proof
        def reconcile(path, *, expected_sha256):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected_sha256)
            self.assertTrue(gate._capture_receipt(path).is_file())
            return proof
        with patch.object(gate, "owner_scope_fixture", side_effect=scope), patch.object(
                gate.importlib, "import_module", return_value=SimpleNamespace(
                    snapshot_active_evidence=snapshot, reconcile_snapshot=reconcile)):
            yield dst

    def invoke_capture(self, dst):
        return gate.capture_owner_schema_fixture("b"*32, jobs=self.jobs, storage_root=self.path.parent,
                      destination=dst, dispatch_root=self.path.parent, background_root=dst.parent)

    def test_owner_snapshot_not_published_after_gate_changes(self):
        for recheck in (1, 2):
            with self.subTest(recheck=recheck):
                with self.capture_fixture(fail_recheck=recheck) as dst:
                    with self.assertRaisesRegex(ValueError, "scope changed during capture"):
                        self.invoke_capture(dst)
                    self.assertEqual(list(dst.parent.iterdir()), [])
                    dst.parent.rmdir()

    def test_owner_snapshot_publishes_verified_pair(self):
        with self.capture_fixture() as dst:
            result = self.invoke_capture(dst)
            self.assertTrue(result["owner_capture_receipt_preserved"])
            self.assertFalse(result["backup_admitted"])
            receipt = gate._capture_receipt(dst)
            self.assertEqual(dst.read_bytes(), b"fixture")
            self.assertEqual(json.loads(receipt.read_text())["bytes"], 7)
            self.assertEqual(dst.stat().st_nlink, 1)
            self.assertEqual(receipt.stat().st_nlink, 1)

    def test_owner_snapshot_rejects_broad_proof_and_uncertain_capture(self):
        with self.capture_fixture(proof_update={"active_schema_handoff_verified": True}) as dst:
            with self.assertRaisesRegex(ValueError, "canonical schema capture proof unavailable"):
                self.invoke_capture(dst)
            self.assertEqual(list(dst.parent.iterdir()), [])
            dst.parent.rmdir()
        with self.capture_fixture(owner_failure=True) as dst:
            with self.assertRaisesRegex(OSError, "owner publication uncertain"):
                self.invoke_capture(dst)
            self.assertEqual(list(dst.parent.iterdir()), [])

    def test_owner_snapshot_no_clobber_existing_receipt_or_sidecar(self):
        with self.capture_fixture() as dst:
            for suffix in (".capture.json", "-wal", "-shm", "-journal", ""):
                conflict = Path(str(dst) + suffix)
                conflict.write_bytes(b"protected")
                with self.assertRaises(FileExistsError):
                    self.invoke_capture(dst)
                self.assertEqual(conflict.read_bytes(), b"protected")
                self.assertEqual(list(dst.parent.iterdir()), [conflict])
                conflict.unlink()

    def test_owner_receipt_change_before_database_publish_fails_closed(self):
        with self.capture_fixture() as dst:
            real_sync = os.fsync
            first = True
            def change_receipt(fd):
                nonlocal first
                if first:
                    first = False
                    gate._capture_receipt(dst).write_text("{}")
                return real_sync(fd)
            with patch.object(gate.os, "fsync", side_effect=change_receipt):
                with self.assertRaisesRegex(ValueError, "verified owner receipt changed"):
                    self.invoke_capture(dst)
            self.assertEqual(list(dst.parent.iterdir()), [])

    def test_owner_snapshot_post_publish_error_preserves_pair(self):
        with self.capture_fixture() as dst:
            real_sync = os.fsync
            sync_count = 0
            def fault(fd):
                nonlocal sync_count
                sync_count += 1
                if sync_count == 2:
                    raise OSError("fixture durability failure")
                return real_sync(fd)
            with patch.object(gate.os, "fsync", side_effect=fault):
                with self.assertRaises(gate.OwnerFixturePublicationUncertain):
                    self.invoke_capture(dst)
            self.assertEqual(dst.read_bytes(), b"fixture")
            self.assertTrue(gate._capture_receipt(dst).is_file())

    def test_cooperating_gate_cannot_prove_arbitrary_file_writer_exclusion(self):
        token="b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        with self.canonical_owner_fixture() as (d,b,broker,binding), patch.object(
                gate,"units_drained",return_value=True), patch.object(
                gate,"legacy_dispatchers_drained",return_value=True), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(
                    held_owner_boundary=self.synthetic_owner(d,b,binding,[]))):
            with gate.owner_scope_fixture(token,jobs=self.jobs,dispatch_root=d,
                                          background_root=b,broker_state_dir=broker) as proof:
                raw=self.path.parent/"uncooperative-fixture"
                raw.write_bytes(b"raw write outside advisory locks")
                self.assertTrue(raw.exists())
                self.assertFalse(proof["external_writer_exclusion_verified"])
                self.assertFalse(proof["backup_admitted"])


if __name__ == "__main__":
    unittest.main()
