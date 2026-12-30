"""Synthetic preflight and hosted admission for explicit enrollment maintenance."""
from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
import unittest

from gway_remote import bootstrap_profile_migration, enrollment_id_migration
from gway_remote.enrollment_maintenance_preflight import ready
from tests.support.ledger_migration_1359 import legacy_fixture

ROOT = Path(__file__).resolve().parents[2]
NOW = "2026-01-01T00:00:00+00:00"


class EnrollmentMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.sqlite"
        self.backups = Path(self.temp.name) / "backup"
        self.backups.mkdir()
        with closing(sqlite3.connect(self.path)) as db:
            legacy_fixture(db, policy=True)

    def preflight(self):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                return ready(db, NOW)
            finally:
                self.assertEqual(self.path.read_bytes(), before)

    def test_rehearse_both_migrations_and_decline_partial(self):
        self.assertEqual(self.preflight(), "legacy")
        self.assertEqual(enrollment_id_migration.migrate(self.path, self.backups), "migrated")
        with self.assertRaisesRegex(RuntimeError, "partial migration"):
            self.preflight()
        self.assertEqual(bootstrap_profile_migration.migrate(self.path, self.backups), "migrated")
        self.assertEqual(self.preflight(), "current")
        self.assertEqual(len(list(self.backups.iterdir())), 2)

    def test_live_session_blocks_before_first_migration(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at) VALUES "
                       "('inv','gway-901','synthetic','2099-01-01T00:00:00+00:00')")
            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                       "VALUES ('session','synthetic','inv','gway-901','2099-01-01T00:00:00+00:00')")
            db.commit()
        with self.assertRaisesRegex(RuntimeError, "live bootstrap"):
            self.preflight()
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_pending_lifecycle_blocks_before_write(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE operations SET state='reserved' WHERE id='2'")
            db.commit()
        with self.assertRaisesRegex(RuntimeError, "pending enrollment"):
            self.preflight()
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_script_order_and_explicit_workflow_guard(self):
        script = ROOT / "scripts/watchtower-enrollment-maintenance.sh"
        workflow = (ROOT / ".github/workflows/watchtower-enrollment-migrate.yml").read_text()
        subprocess.run(["sh", "-n", str(script)], check=True)
        body = script.read_text()
        self.assertLess(body.index("operator_deploy_lock_acquire"), body.index('state="$(preflight)"'))
        self.assertLess(body.index('state="$(preflight)"'), body.index('sudo -n systemctl stop'))
        self.assertLess(body.index('[ "$(preflight)" = legacy ]'), body.index("attempted=true"))
        self.assertLess(body.index("watchtower-enrollment-id-migration.yml"), body.index("watchtower-bootstrap-profile-migration.yml"))
        self.assertLess(body.index('[ "$(preflight)" = current ]'), body.index("watchtower-enrollment-refresh.yml"))
        self.assertIn('[ "$attempted" = false ]', body)
        self.assertIn("inputs.apply_migrations == true", workflow)
        self.assertIn("needs.admission.outputs.enrollment_migrate == 'true'", workflow)
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", workflow)
        self.assertNotIn("  push:", workflow)
        self.assertNotIn("gway-001", workflow)

    def test_admission_only_protected_reviewed_main_and_explicit_input(self):
        authorize = runpy.run_path(str(ROOT / "scripts/authorize-backend-release.py"))["authorize"]
        sha, head = "a"*40, "b"*40
        env = dict(TARGET_SHA=sha, REQUESTED_SHA=sha, GITHUB_RUN_ATTEMPT="1",
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_REPOSITORY="arthexis/gway-remote", GITHUB_ACTOR="arthexis",
                   GITHUB_TRIGGERING_ACTOR="arthexis", REQUESTED_MODE="migrate-enrollment",
                   REQUESTED_MIGRATIONS="true",
                   GITHUB_WORKFLOW_REF="arthexis/gway-remote/.github/workflows/watchtower-enrollment-migrate.yml@refs/heads/main")
        rows = {
            "branches/main": {"protected": True, "commit": {"sha": sha}},
            f"commits/{sha}/pulls?per_page=100": [
                {"merge_commit_sha": sha, "merged_at": "yes", "base": {"ref": "main"}, "head": {"sha": head}}],
            f"git/commits/{sha}": {"tree": {"sha": "c"*40}},
            f"git/commits/{head}": {"tree": {"sha": "c"*40}},
            f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100": {
                "total_count": 1, "workflow_runs": [
                    {"head_sha": head, "event": "pull_request", "run_number": 1, "run_attempt": 1,
                     "status": "completed", "conclusion": "success"}]},
        }
        self.assertEqual(authorize(env, sha, rows.__getitem__), {
            "sha": sha, "attempt": "1", "deploy": "false",
            "watchtower_deploy": "false", "enrollment_migrate": "true"})
        for key, bad in (("REQUESTED_MIGRATIONS", "false"), ("GITHUB_WORKFLOW_REF", "wrong"),
                         ("REQUESTED_SHA", head), ("GITHUB_ACTOR", "other")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                authorize({**env, key: bad}, sha, rows.__getitem__)
        with self.assertRaises(ValueError):
            authorize(env, sha, {**rows, "branches/main": {"protected": False,
                                                            "commit": {"sha": sha}}}.__getitem__)
