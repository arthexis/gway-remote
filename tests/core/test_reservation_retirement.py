"""Isolated persisted executor and broker entry points."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gway_remote import mcp_deployment_broker as broker
from gway_remote import node_exec_worker as worker


class ExecutorBoundary(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.jobs = worker.Jobs(Path(directory.name) / "jobs.sqlite3", max_active=1)

    def test_unknown_history_survives_normal_submission(self):
        with self.jobs.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                       ("a"*32, "gway-001", "true", "unknown", "2026-12-16T00:00:00Z"))
        launch = Mock()
        with patch.object(worker, "require_account"), patch.object(
                worker, "selected_user", return_value="fixture"), patch.object(
                worker, "user_manager_env", return_value={}):
            self.jobs.submit("gway-001", "true", request_id="b"*32, execute=launch)
        launch.assert_called_once()
        self.assertEqual(self.jobs.row("a"*32)["status"], "unknown")
        with broker._admission(self.jobs):
            pass

    def test_executor_upgrade_still_protects_publication(self):
        self.jobs.freeze_admission("d"*32)
        with self.assertRaises(PermissionError), broker._admission(self.jobs):
            self.fail("publication during upgrade")
        with self.assertRaises(RuntimeError):
            self.jobs.thaw_admission("e"*32)
        self.jobs.thaw_admission("d"*32)
