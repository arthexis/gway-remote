"""Disposable request generations using the unchanged broker and real Jobs."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch

from gway_remote import broker_generation as generation
from gway_remote import mcp_deployment_broker as broker
from tests.core import test_box_capture_scope as fixture


class Generation(unittest.TestCase):
    def setUp(self):
        case = self.case = fixture.CaptureTests("test_both_modes")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.jobs.thaw_admission(case.token)
        self.rid = "e"*32
        self.root = case.state.parent
        self.operator = self.root / "operator.lock"
        self.operator.touch(mode=0o600)
        runner = self.root / "publish"
        runner.write_text("#!/bin/sh\nexit 87\n")
        runner.chmod(0o700)
        decl = dict(checkout=str(self.root), runner=str(runner), revision="a"*40)
        self.opts = dict(state_dir=case.state, jobs=case.jobs, resolve=lambda _: decl)
        with patch.object(broker, "_require_current_package"):
            broker.accept("demo", self.rid, expected_revision="a"*40,
                          spawn=lambda *a, **kw: None, **self.opts)
        self.path = broker._request_path(self.rid, case.state)
        self.raw = self.path.read_bytes()
        self.pin = generation.preview(case.state, self.rid)["approval"]

    def revoke(self):
        return generation.revoke(self.case.state, self.case.jobs, self.rid, self.pin, self.operator)

    def verify_retired(self):
        result = self.revoke()
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(self.revoke(), result)
        saved = self.path.read_bytes()
        record = json.loads(saved)
        self.assertEqual(generation.checked_original(record, self.rid), self.raw)
        self.assertNotIn("cleanup_verified", record)
        self.assertNotIn("finished_at", record)
        self.assertIsNone(record["mutated"])
        retry = broker.accept("demo", self.rid, expected_revision="a"*40,
                              spawn=self.fail, **self.opts)
        self.assertEqual(retry["state"], "uncertain")
        self.assertNotIn("revocation", retry)
        with self.assertRaises(PermissionError):
            broker.worker("demo", self.rid, **self.opts)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertTrue(self.case.jobs.try_freeze_idle_for_maintenance(self.case.token))
        self.assertFalse(broker.maintenance_broker_idle(self.case.token, jobs=self.case.jobs,
                                                       state_dir=self.case.state))

    def test_restart_and_capture_independence(self):
        self.verify_retired()
        # Fresh interpreter, legacy broker claim path without the new module.
        script = """import sys
from pathlib import Path
from gway_remote import mcp_deployment_broker as b
try:
    b.worker('demo', sys.argv[2], state_dir=Path(sys.argv[1]), resolve=lambda _: {})
except PermissionError as exc:
    if str(exc) == 'deployment worker already claimed':
        sys.exit(0)
raise SystemExit(1)"""
        subprocess.run([sys.executable, "-B", "-c", script, str(self.case.state), self.rid],
                       check=True, timeout=5)
        with self.case.hold() as check:
            check()
        with self.assertRaisesRegex(ValueError, "capture-expired"), self.case.hold() as check:
            check()
            self.case.effects = ("unfinished-publication",)
            with self.assertRaises(ValueError):
                check()
            self.case.effects = ()
            with self.assertRaises(ValueError):
                check()
            # Invalidated scope must also reject teardown.

    def test_busy_locks_lease_and_pending(self):
        case = self.case
        for path in (case.state / broker.LOCK_NAME, self.operator,
                     case.state / (".request-lock-" + self.path.stem)):
            path.touch(mode=0o600, exist_ok=True)
            with path.open() as fd, self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.revoke()
        case.jobs.freeze_admission(case.token)
        with self.assertRaises(ValueError):
            self.revoke()
        case.jobs.thaw_admission(case.token)
        (case.state / broker.PENDING).touch(mode=0o600)
        with self.assertRaises(ValueError):
            self.revoke()
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_worker_first(self):
        claimed, release = Event(), Event()
        def pause(*args, **kwargs):
            claimed.set()
            if not release.wait(3):
                raise RuntimeError("timeout")
            raise RuntimeError("disposable worker ended")
        with patch.object(broker.canary_deploy, "transaction", side_effect=pause), ThreadPoolExecutor(1) as pool:
            task = pool.submit(broker.worker, "demo", self.rid, **self.opts)
            try:
                self.assertTrue(claimed.wait(3))
                with self.assertRaises(ValueError):
                    self.revoke()
            finally:
                release.set()
            self.assertEqual(task.result(4)["state"], "failed")
        self.assertNotIn("revocation", json.loads(self.path.read_bytes()))

    def test_old_preview_and_interruption(self):
        with patch.object(broker, "_write_receipt", side_effect=OSError), self.assertRaises(OSError):
            self.revoke()
        self.assertEqual(self.path.read_bytes(), self.raw)
        with broker._transition_scope(self.case.state), self.assertRaises(BlockingIOError):
            self.revoke()
        self.path.write_bytes(self.raw + b" ")
        with self.assertRaises(ValueError):
            self.revoke()
        self.assertEqual(self.path.read_bytes(), self.raw + b" ")

    def test_late_worker_without_transition_fence(self):
        # A pre-fence worker still holds the original request lock before
        # re-reading the claim. Exercise that path on both sides of commit.
        write = broker._write_receipt
        def during(path, payload):
            with self.assertRaises(BlockingIOError):
                broker._run_worker("demo", self.rid, **self.opts)
            write(path, payload)
        with patch.object(broker, "_write_receipt", side_effect=during):
            self.revoke()
        with self.assertRaises(PermissionError):
            broker._run_worker("demo", self.rid, **self.opts)

