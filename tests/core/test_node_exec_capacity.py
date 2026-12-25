"""Hardware-free capacity publication against the real admission ledger."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import local_status_snapshot, node_exec_worker as worker
from gway_remote.node_exec_contract import auto_candidates


class CapacityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(worker, "state_dir", return_value=root))
        self.enterContext(patch.object(worker, "selected_user", return_value="fixture"))
        self.enterContext(patch.object(worker, "require_account"))
        self.enterContext(patch.object(worker, "user_manager_env", return_value={}))
        self.enterContext(patch.object(local_status_snapshot, "runtime_directory", return_value=root))
        self.jobs = worker.Jobs(max_active=8)
        self.path = root / worker.CAPACITY_NAME

    def read(self):
        raw = self.path.read_text()
        self.assertNotIn("private", raw)
        result = json.loads(raw)
        with self.jobs.connection() as db:
            self.assertEqual(result["used"], self.jobs.active_slots(db))
        return result

    def submit(self, runtime):
        return self.jobs.submit("gway-004", "echo private", execute=lambda *a, **kw: None,
                                experimental_profile=auto_candidates(runtime, 1)[0])

    def test_auto_full_and_restart(self):
        self.assertFalse(worker.publish_capacity(self.jobs))
        self.assertFalse(self.jobs.path.exists())
        for runtime in (1, 61, 301, 300):
            self.submit(runtime)
        full = self.read()
        self.assertEqual(full["profiles"], {"default": 1, "standard": 2, "extended": 1})
        self.assertEqual((full["used"], full["capacity"], full["reserved"]), (8, 8, 4))
        self.path.unlink()
        self.assertTrue(worker.publish_capacity(worker.Jobs(max_active=8)))
        self.assertEqual(self.read()["used"], 8)
        self.assertEqual(self.read()["ttl_seconds"], 60)

    def test_staged_and_unverified_remain_charged_until_release(self):
        job = self.submit(301)
        other = self.submit(1)
        with self.jobs.connection() as db:
            worker._permit_profile_transition(db, job, True)
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
            worker._permit_profile_transition(db, job, False)
            db.execute("INSERT INTO job_cleanup(id,cgroup,boot,namespace) VALUES (?, 'a','b','c')", (job,))
            db.execute("UPDATE jobs SET created_at='2000-01-01T00:00:00Z' WHERE id=?", (other,))
        worker._save_outcome(self.jobs, job, "succeeded", 0, b"private", False, managed=True)
        data = self.read()
        self.assertEqual((data["used"], data["cleanup_slots"], data["unknown_slots"]), (4, 3, 1))
        self.assertEqual(sum(data["profiles"].values()), 0)
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertTrue(self.jobs.finalize_cleanup(job))
        self.assertEqual(self.read()["used"], 1)
        self.jobs.reconcile(other, execute=lambda *a, **kw: worker.subprocess.CompletedProcess([], 0, "inactive"))
        self.assertEqual(self.read()["used"], 0)

    def test_failed_display_does_not_block_launch(self):
        with patch.object(local_status_snapshot, "runtime_directory", side_effect=OSError):
            job = self.submit(1)
        self.assertEqual(self.jobs.row(job)["status"], "queued")
        self.assertFalse(self.path.exists())
