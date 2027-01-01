"""Only synthetic owner state and a disposable executor ledger."""
import fcntl
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from gway_remote import broker_history as h
from gway_remote import mcp_deployment_broker as b
from tests.core.test_mcp_deployment_broker import DECL


class Archive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        local = patch.object(b.canary_deploy, "local", return_value=False)
        local.start()
        self.addCleanup(local.stop)
        self.jobs = b.Jobs(self.state / "jobs.sqlite3")
        with self.jobs.connection():
            pass
        self.rid = "a"*32
        self.path = b._request_path(self.rid, self.state)
        self.lock = self.state / (".request-lock-" + self.path.stem)
        for p in [self.lock, self.state / b.LOCK_NAME]:
            p.touch(mode=0o600)
        self.row = dict(application="agentops", request_id=self.rid, state="succeeded",
                        revision=DECL["revision"], declaration_sha256=b._declaration_digest(DECL),
                        phase="terminal", exit_code=0, installed_revision=DECL["revision"],
                        health=True, cleanup_verified=True, finished_at="2026-01-01T00:00:00+00:00")
        b._write_receipt(self.path, self.row)
        self.status = b._receipt_path("agentops", self.state)
        b._write_receipt(self.status, dict(self.row, request_id="b"*32,
                                          finished_at="2026-01-02T00:00:00+00:00"))
        self.pin = self.apply()["consent_sha256"]
        self.original = self.path.read_bytes()

    def apply(self, pin=None):
        return h.operate(self.state, self.jobs, self.rid, pin)

    def test_replay_and_lookup_after_archive(self):
        before = self.status.read_bytes()
        self.assertEqual(self.apply(self.pin)["status"], "archived")
        self.assertEqual(self.apply()["status"], "archived")
        self.assertEqual(before, self.status.read_bytes())
        self.assertIn("archive_sha256", json.loads(self.path.read_bytes()))
        resolve = lambda _: DECL
        self.assertEqual(b.request_status("agentops", self.rid, state_dir=self.state,
                                          resolve=resolve), self.row)
        with patch.object(b, "_eligible", return_value=DECL):
            result = b.accept("agentops", self.rid, expected_revision=DECL["revision"],
                          state_dir=self.state, resolve=resolve, spawn=self.fail)
        self.assertEqual(result, self.row)

    def test_launcher_identity_survives_archive(self):
        row = dict(self.row, launcher_uid=1000)
        b._write_receipt(self.path, row)
        pin = self.apply()["consent_sha256"]
        self.assertEqual(self.apply(pin)["status"], "archived")
        self.assertEqual(b.request_status("agentops", self.rid, state_dir=self.state,
                                          resolve=lambda _: DECL), row)

    def test_invalid_launcher_identity_cannot_be_archived(self):
        for uid in (True, -1, "private", 2**32):
            b._write_receipt(self.path, dict(self.row, launcher_uid=uid))
            self.assertFalse(self.apply()["eligible"])

    def test_denials_leave_receipt_intact(self):
        with self.assertRaises(ValueError):
            self.apply("c"*64)
        with b._transition_scope(self.state), self.assertRaises(BlockingIOError):
            self.apply(self.pin)
        with self.lock.open() as fd, self.assertRaises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.apply(self.pin)
        token = "f"*32
        self.jobs.freeze_admission(token)
        with self.assertRaises(ValueError):
            self.apply(self.pin)
        self.jobs.thaw_admission(token)
        (self.state / b.PENDING).touch(mode=0o600)
        with self.assertRaises(ValueError):
            self.apply(self.pin)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_unknown_cleanup_and_lease(self):
        for change in [dict(state="accepted"), dict(state="running"), dict(state="uncertain"),
                       dict(cleanup_verified=None), dict(cleanup_verified=1), dict(lease="active"),
                       dict(cleanup_pending=True), dict(health=False), dict(state="failed")]:
            b._write_receipt(self.path, dict(self.row, **change))
            self.assertFalse(self.apply()["eligible"])
            with self.assertRaises(ValueError):
                self.apply(self.pin)
        self.assertFalse(list(self.state.glob("archive-*")))

    def test_crash_after_archive_then_resume(self):
        write = b._write_receipt

        def crash(path, row):
            if path == self.path:
                raise OSError("interrupted before commit")
            write(path, row)
        with patch.object(b, "_write_receipt", side_effect=crash), self.assertRaises(OSError):
            self.apply(self.pin)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.apply(self.pin)["status"], "archived")
        archive, = self.state.glob("archive-*")
        archive.write_text("{}")
        with self.assertRaises((ValueError, KeyError)):
            self.apply()

    def test_preview_invalidated(self):
        b._write_receipt(self.path, dict(self.row, mutated=True))
        with self.assertRaises(ValueError):
            self.apply(self.pin)
        self.assertFalse(list(self.state.glob("archive-*")))

