"""Existing executor gate is reused; tests never touch installed state."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace
import json
import fcntl
import os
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

    def test_busy_or_unknown_never_freezes(self):
        for state in ("queued", "running", "unknown"):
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
        self.assertFalse(self.jobs.try_freeze_idle_for_maintenance("b"*32))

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

    def test_owner_boundary_is_retained_and_never_admits_backup(self):
        held = []
        @contextmanager
        def owner(root, background_root):
            held.append(root)
            try:
                yield {"dispatch_gate_held":True,"known_writer_locks_held":True,
                       "dispatch_records_terminal":True,"background_covered":True,
                       "cooperating_workspace_writers_covered":True,
                       "known_background_unit_cleanup_verified":True}
            finally:
                held.clear()
        with patch.object(gate,"maintenance_scope_status",return_value={"remote_scope_ready":True}), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(held_owner_boundary=owner)):
            with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=self.path.parent,background_root=self.path.parent/'background') as report:
                self.assertEqual(held,[self.path.parent])
                self.assertTrue(report["owner_dispatch_scope_held"])
                self.assertTrue(report["owner_background_scope_held"])
                self.assertFalse(report["backup_admitted"])
                self.assertIn("customer_activity",report["uncovered"])
            self.assertEqual(held,[])

    def test_owner_scope_change_defers_and_releases_fixture_context(self):
        held = []
        @contextmanager
        def owner(root, background_root):
            held.append(root)
            try:
                yield {"dispatch_gate_held":True,"known_writer_locks_held":True,
                       "dispatch_records_terminal":True,"background_covered":True,
                       "cooperating_workspace_writers_covered":True,
                       "known_background_unit_cleanup_verified":True}
            finally:
                held.clear()
        with patch.object(gate,"maintenance_scope_status",side_effect=[
                {"remote_scope_ready":True},{"remote_scope_ready":False}]), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(held_owner_boundary=owner)):
            with self.assertRaises(ValueError):
                with gate.owner_scope_fixture("b"*32,jobs=self.jobs,dispatch_root=self.path.parent,background_root=self.path.parent/'background'):
                    self.fail("scope changed")
        self.assertEqual(held,[])

    def test_owner_snapshot_not_published_after_gate_changes(self):
        parent=self.path.parent/"private-stage"
        parent.mkdir(mode=0o700)
        destination=parent/"evidence.db"
        @contextmanager
        def scope(*args,**kwargs):
            yield {"remote_scope_ready":True,"backup_admitted":False}
        def snapshot(storage,path):
            path.write_bytes(b"fixture")
            path.chmod(0o600)
            return {"bytes":7,"single_database_consistent":True,
                    "canonical_deploy_lock_held_during_capture":True,
                    "active_schema_rechecked":True,"active_schema_handoff_verified":True}
        with patch.object(gate,"owner_scope_fixture",side_effect=scope), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(snapshot_active_evidence=snapshot)), patch.object(
                gate,"maintenance_scope_status",return_value={"remote_scope_ready":False}):
            with self.assertRaisesRegex(ValueError,"scope changed during capture"):
                gate.capture_owner_schema_fixture("b"*32,jobs=self.jobs,storage_root=self.path.parent,
                    destination=destination,dispatch_root=self.path.parent,background_root=parent)
        self.assertFalse(destination.exists())
        self.assertEqual(list(parent.iterdir()),[])

    def test_cooperating_gate_cannot_prove_arbitrary_file_writer_exclusion(self):
        state=self.path.parent/"broker"
        state.mkdir(mode=0o700)
        token="b"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(token))
        @contextmanager
        def owner(root,background_root):
            yield {"dispatch_gate_held":True,"known_writer_locks_held":True,
                   "dispatch_records_terminal":True,"background_covered":True,
                   "cooperating_workspace_writers_covered":True,
                   "known_background_unit_cleanup_verified":True}
        with patch.object(gate,"units_drained",return_value=True), patch.object(
                gate,"legacy_dispatchers_drained",return_value=True), patch.object(
                gate.importlib,"import_module",return_value=SimpleNamespace(held_owner_boundary=owner)):
            with gate.owner_scope_fixture(token,jobs=self.jobs,dispatch_root=self.path.parent,
                    background_root=self.path.parent,broker_state_dir=state) as proof:
                raw=self.path.parent/"uncooperative-fixture"
                raw.write_bytes(b"raw write outside advisory locks")
                self.assertTrue(raw.exists())
                self.assertFalse(proof["external_writer_exclusion_verified"])
                self.assertFalse(proof["backup_admitted"])


if __name__ == "__main__":
    unittest.main()
