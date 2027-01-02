"""Hermetic regressions for #981. No systemd units, real job DB, or network."""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import selectors
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from gway_remote import node_exec_worker as worker


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "waitid"),
                     "Linux process-group semantics")
class NodeExecRobustness981(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="gway981-"))
        self.path = Path(directory) / "jobs.sqlite3"
        self.stack.enter_context(patch.object(worker, "require_account"))
        self.stack.enter_context(patch.object(worker, "selected_user", return_value="synthetic"))
        self.stack.enter_context(patch.object(worker, "user_manager_env", return_value={}))
        self.stack.enter_context(patch.object(worker, "command_environment", return_value=os.environ.copy()))
        self.stack.enter_context(patch.object(worker, "configured_max_active", return_value=3))
        self.stack.enter_context(patch.object(worker, "_cgroup_identity", return_value=("boot", "namespace")))
        self.jobs = worker.Jobs(self.path, max_active=3)
        self.launch = Mock(return_value=types.SimpleNamespace(stdout=""))
        self.counter = 10000

    def key(self):
        self.counter += 1
        return f"{self.counter:032x}"

    def submit(self, command="true"):
        key = self.key()
        self.jobs.submit("gway-001", command, request_id=key, execute=self.launch)
        return key

    def run_worker(self, key):
        with patch.object(worker, "Jobs", return_value=self.jobs):
            return worker.worker(self.path, key)

    def test_new_dispatch_runs_after_history_compaction(self):
        effect = self.path.parent / "new-request"
        command = "printf x >> " + shlex.quote(str(effect))
        with patch.object(worker, "MAX_HISTORY", 1):
            first = self.submit(command)
            self.assertEqual(self.run_worker(first), 0)
            second = self.submit("true")
            self.assertEqual(self.run_worker(second), 0)
            with self.jobs.connection() as db:
                self.assertEqual([row["id"] for row in db.execute("SELECT id FROM jobs")], [second])
            fresh = self.submit(command)
            self.assertEqual(self.run_worker(fresh), 0)
            self.jobs.submit("gway-001", command, request_id=fresh, execute=self.launch)
        self.assertEqual(effect.read_bytes(), b"xx")
        self.assertEqual(self.launch.call_count, 3)

    def test_restore_before_effect_loses_duplicate_protection(self):
        # Negative control for #1262. Never feed a restored queue to a worker
        # without reconciliation. Only a disposable file is affected here.
        effect = self.path.parent / "effect"
        command = "printf x >> " + shlex.quote(str(effect))
        key = self.submit(command)
        copy = self.path.parent / "offline.sqlite3"
        copy.touch(mode=0o600)
        with self.jobs.connection() as source, sqlite3.connect(copy) as dest:
            source.backup(dest)
        self.assertEqual(self.run_worker(key), 0)
        self.assertEqual(self.jobs.row(key)["status"], "succeeded")
        self.jobs.submit("gway-001", command, request_id=key, execute=self.launch)
        self.launch.assert_called_once()
        self.assertEqual(effect.read_bytes(), b"x")
        restored = worker.Jobs(copy, max_active=3)
        self.assertEqual(restored.row(key)["status"], "queued")
        with patch.object(worker, "Jobs", return_value=restored):
            self.assertEqual(worker.worker(copy, key), 0)
        self.assertEqual(effect.read_bytes(), b"xx")

    def test_crash_after_effect_before_outcome_does_not_prove_failure(self):
        effect = self.path.parent / "receipt"
        command = "printf x >> " + shlex.quote(str(effect))
        key = self.submit(command)
        with patch.object(worker, "_save_outcome", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.run_worker(key)
        self.assertEqual(effect.read_bytes(), b"x")
        self.assertEqual(self.jobs.row(key)["status"], "running")
        reopened = worker.Jobs(self.path, max_active=3)
        inactive = Mock(return_value=types.SimpleNamespace(stdout="inactive"))
        self.assertEqual(reopened.reconcile(key, execute=inactive), "unknown")
        reopened.submit("gway-001", command, request_id=key, execute=self.launch)
        self.launch.assert_called_once()
        self.assertEqual(self.run_worker(key), 1)
        self.assertEqual(effect.read_bytes(), b"x")

    def age(self, key):
        created = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        with self.jobs.connection() as db:
            db.execute("UPDATE jobs SET created_at=? WHERE id=?", (created, key))

    def test_resume_live_prefix_from_reopened_job_and_cancel(self):
        from concurrent.futures import ThreadPoolExecutor
        key = self.submit("printf 'first'; sleep 12; printf 'late'")
        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(self.run_worker, key)
            reopened = worker.Jobs(self.path, max_active=3)
            deadline = time.monotonic() + 6
            try:
                while time.monotonic() < deadline:
                    first = reopened.result(key)
                    if first["stdout"]:
                        break
                    time.sleep(0.05)
                self.assertEqual((first["status"], first["stdout"]), ("running", "first"))
                offset = first["progress"]["resume_cursor"]
                self.assertEqual(offset, 5)
                self.assertEqual(reopened.result(key, offset)["stdout"], "")
            finally:
                with reopened.connection() as db:
                    db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (key,))
                done.result(timeout=5)
        self.assertEqual(reopened.result(key, offset)["status"], "cancelled")
        self.assertEqual(reopened.result(key)["stdout"], "first")
        reopened.checkpoint_output(key, b"late snapshot", False)
        self.assertEqual(reopened.result(key)["stdout"], "first")

    def test_resume_byte_offsets_do_not_split_multibyte_output(self):
        key = self.submit()
        with self.jobs.connection() as db:
            db.execute("UPDATE jobs SET status='running',started_at=?,cancel_requested=1 WHERE id=?",
                       (worker.utcnow(), key))
        size = worker.DEFAULT_LIMITS["max_output_chunk_bytes"]
        prefix = b"x" * (size - 1)
        payload = prefix + "€".encode()
        self.jobs.checkpoint_output(key, payload[:-2], False)
        first = self.jobs.result(key)
        self.assertEqual(first["stdout"], prefix.decode())
        self.assertTrue(first["progress"]["cancel_requested"])
        self.assertEqual(first["progress"]["resume_cursor"], len(prefix))
        self.jobs.checkpoint_output(key, payload, False)
        self.assertEqual(self.jobs.result(key)["cursor"], str(len(prefix)))
        second = self.jobs.result(key, len(prefix))
        self.assertEqual(second["stdout"], "€")
        self.assertEqual(second["progress"]["resume_cursor"], len(payload))
        self.assertIsNone(second["cursor"])

    def test_canonical_worker_cli_preserves_managed_entry_and_validates_id(self):
        key = self.key()
        for argv in (["worker","--database",str(self.path),"--run",key],
                     ["worker","--run",key,"--database",str(self.path)]):
            with patch.object(worker.sys,"argv",argv), \
                 patch.object(worker,"worker",return_value=0) as execute, \
                 patch.object(worker.signal,"signal") as handler, \
                 patch.object(worker,"Jobs",side_effect=AssertionError("duplicate Jobs initialization")):
                self.assertEqual(worker.main(),0)
                execute.assert_called_once_with(str(self.path),key,managed=True)
                self.assertEqual(handler.call_args.args[0],worker.signal.SIGUSR1)
        with patch.object(worker.sys,"argv",["worker","--database",str(self.path),"--run","bad"]), \
             patch.object(worker,"worker") as execute:
            with self.assertRaises(ValueError):
                worker.main()
            execute.assert_not_called()

    def test_managed_worker_launch_pins_imported_release(self):
        key = self.submit()
        argv = self.launch.call_args.args[0]
        self.assertNotIn("--setenv=PYTHONPATH=/opt/gway-remote", argv)
        index = argv.index("-c")
        self.assertEqual(argv[index-2:index], ["-I", "-B"])
        self.assertEqual(argv[index+2], str(worker.PACKAGE_DIRECTORY.parent))
        self.assertIn("gway_remote.node_exec_worker", argv[index+1])
        self.assertEqual(argv[-2:], ["--run", key])

    def test_eof_does_not_end_running_child(self):
        command = "exec " + shlex.join([sys.executable, "-c",
            "import os,time;os.close(1);os.close(2);time.sleep(2.5)"])
        key = self.submit(command)
        self.assertEqual(self.run_worker(key), 0)
        result = self.jobs.result(key)
        self.assertEqual((result["status"], result["exit_code"]), ("succeeded", 0))
        self.assertEqual(result, self.jobs.result(key))

    def test_eof_still_obeys_deadline(self):
        command = "exec " + shlex.join([sys.executable, "-c",
            "import os,time;os.close(1);os.close(2);time.sleep(5)"])
        key = self.submit(command)
        with patch.object(worker, "JOB_TIMEOUT", 0.4):
            self.run_worker(key)
        self.assertEqual(self.jobs.result(key)["status"], "timed_out")

    def test_eof_still_obeys_cancel_intent(self):
        command = "exec " + shlex.join([sys.executable, "-c",
            "import os,time;os.close(1);os.close(2);time.sleep(5)"])
        key = self.submit(command)
        original = self.jobs.cancellation_requested
        seen = 0

        def cancelled(job_id):
            nonlocal seen
            seen += 1
            if seen == 4:
                with self.jobs.connection() as db:
                    db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (key,))
            return original(job_id)

        with patch.object(self.jobs, "cancellation_requested", side_effect=cancelled):
            self.run_worker(key)
        self.assertEqual(self.jobs.result(key)["status"], "cancelled")

    def test_lost_launch_ack_before_claim_preserves_at_most_once(self):
        key = self.key()
        lost = Mock(side_effect=subprocess.TimeoutExpired("synthetic-systemd", 10))
        with self.assertRaisesRegex(RuntimeError, "systemd launch timeout"):
            self.jobs.submit("gway-001", "true", request_id=key, execute=lost)
        row = self.jobs.row(key)
        self.assertEqual(row["status"], "queued")
        self.assertIsNone(row["finished_at"])
        self.assertEqual(self.jobs.submit("gway-001", "true", request_id=key,
                                          execute=self.launch), key)
        self.launch.assert_not_called()
        self.assertEqual(self.run_worker(key), 0)
        self.assertEqual(self.jobs.result(key)["status"], "succeeded")
        self.assertEqual(self.jobs.result(key)["stderr"], "")

    def test_lost_launch_ack_after_claim_preserves_running(self):
        key = self.key()

        def claimed(*args, **kwargs):
            with self.jobs.connection() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
            raise subprocess.TimeoutExpired("synthetic-systemd", 10)

        with self.assertRaises(RuntimeError):
            self.jobs.submit("gway-001", "true", request_id=key, execute=claimed)
        self.assertEqual(self.jobs.row(key)["status"], "running")
        self.jobs.submit("gway-001", "true", request_id=key, execute=self.launch)
        self.launch.assert_not_called()

    def test_lost_launch_ack_reconciles_without_reexecution(self):
        key = self.key()
        with self.assertRaises(RuntimeError):
            self.jobs.submit("gway-001", "true", request_id=key, execute=Mock(
                side_effect=subprocess.TimeoutExpired("synthetic-systemd", 10)))
        self.age(key)
        original = self.jobs.reconcile
        with patch.object(self.jobs, "reconcile", side_effect=lambda job_id:
                original(job_id, execute=Mock(return_value=types.SimpleNamespace(stdout="inactive")))):
            self.assertEqual(self.jobs.result(key)["status"], "unknown")
        self.assertEqual(self.run_worker(key), 1)
        self.jobs.submit("gway-001", "true", request_id=key, execute=self.launch)
        self.launch.assert_not_called()

    def test_ambiguous_unit_state_is_not_terminal(self):
        key = self.submit()
        for state in ("", "active", "activating", "deactivating", "maintenance"):
            with self.subTest(state=state):
                self.assertEqual(self.jobs.reconcile(key, execute=Mock(
                    return_value=types.SimpleNamespace(stdout=state))), "queued")

    def test_reconciliation_does_not_overwrite_concurrent_claim(self):
        key = self.submit()

        def claimed(*args, **kwargs):
            with self.jobs.connection() as db:
                db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?",
                           (worker.utcnow(), key))
            return types.SimpleNamespace(stdout="inactive")

        self.assertEqual(self.jobs.reconcile(key, execute=claimed), "running")

    def test_cancel_intent_not_proof_of_terminal_outcome(self):
        key = self.submit()
        with self.jobs.connection() as db:
            db.execute("UPDATE jobs SET status='running',cancel_requested=1 WHERE id=?", (key,))
        self.assertEqual(self.jobs.reconcile(key, execute=Mock(
            return_value=types.SimpleNamespace(stdout="inactive"))), "unknown")

    def test_terminal_transaction_rollback_and_stale_poll(self):
        key = self.submit("printf synthetic")
        original = self.jobs.connection

        class Connection:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *args):
                result = self.db.execute(sql, *args)
                if "SET status=?, finished_at=?, exit_code=" in sql:
                    raise sqlite3.OperationalError("injected before commit")
                return result

        @contextmanager
        def fault(**kwargs):
            with original(**kwargs) as db:
                yield Connection(db)

        with patch.object(self.jobs, "connection", side_effect=fault):
            with self.assertRaisesRegex(sqlite3.OperationalError, "injected before commit"):
                self.run_worker(key)
        self.assertEqual(self.jobs.result(key)["status"], "running")
        self.age(key)
        original_reconcile = self.jobs.reconcile
        with patch.object(self.jobs, "reconcile", side_effect=lambda job_id:
                original_reconcile(job_id, execute=Mock(
                    return_value=types.SimpleNamespace(stdout="inactive")))):
            self.assertEqual(self.jobs.result(key)["status"], "unknown")
        reopened = worker.Jobs(self.path, max_active=3)
        self.assertEqual(reopened.result(key)["status"], "unknown")
        self.assertIsNone(reopened.result(key)["exit_code"])

    def test_real_process_death_at_terminal_transaction_boundary(self):
        # A separate interpreter is killed exactly before/after the real SQLite
        # context manager commits. No real systemd unit or installed DB is used.
        script = """
import os, signal, sys
from contextlib import contextmanager
from unittest.mock import patch
from gway_remote import node_exec_worker as w
path, key, phase = sys.argv[1:]
j = w.Jobs(path, max_active=3)
original = j.connection
class Connection:
    def __init__(self, db):
        self.db = db
        self.terminal = False
    def execute(self, sql, *args):
        result = self.db.execute(sql, *args)
        if 'SET status=?, finished_at=?, exit_code=' in sql:
            self.terminal = True
            if phase == 'before':
                os.kill(os.getpid(), signal.SIGKILL)
        return result
@contextmanager
def fault(**kwargs):
    with original(**kwargs) as db:
        proxy = Connection(db)
        yield proxy
    if proxy.terminal and phase == 'after':
        os.kill(os.getpid(), signal.SIGKILL)
with patch.object(w, 'require_account'), patch.object(w, 'Jobs', return_value=j), \\
     patch.object(w, 'command_environment', return_value=os.environ.copy()), \\
     patch.object(j, 'connection', side_effect=fault):
    w.worker(path, key)
"""
        for phase, expected in (("before", "running"), ("after", "succeeded")):
            with self.subTest(phase=phase):
                key = self.submit("printf synthetic")
                proc = subprocess.run(
                    [sys.executable, "-c", script, str(self.path), key, phase],
                    capture_output=True, text=True, timeout=8,
                )
                self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
                reopened = worker.Jobs(self.path, max_active=3)
                with reopened.connection() as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                receipt = reopened.result(key)
                self.assertEqual(receipt["status"], expected)
                if phase == "after":
                    self.assertEqual((receipt["stdout"], receipt["exit_code"]), ("synthetic", 0))
                    self.assertEqual(receipt, reopened.result(key))
                else:
                    self.assertEqual(receipt["stdout"], "")
                    self.assertIsNone(receipt["exit_code"])
                    self.age(key)
                    reconcile = reopened.reconcile
                    with patch.object(reopened, "reconcile", side_effect=lambda job_id:
                            reconcile(job_id, execute=Mock(
                                return_value=types.SimpleNamespace(stdout="inactive")))):
                        self.assertEqual(reopened.result(key)["status"], "unknown")
                duplicate = Mock()
                reopened.submit("gway-001", "printf synthetic", request_id=key, execute=duplicate)
                duplicate.assert_not_called()

    def run_managed(self, key):
        binding = ("/synthetic/" + worker.unit_name(key), "boot", "namespace")
        with patch.object(worker, "Jobs", return_value=self.jobs), \
                patch.object(worker, "_memory_matches", return_value=True), \
                patch.object(worker, "_capture_cgroup", return_value=binding):
            return worker.worker(self.path, key, managed=True)

    def test_staged_outcome_hidden_until_cleanup_and_cancel_is_frozen(self):
        key = self.submit("printf synthetic")
        self.assertEqual(self.run_managed(key), 0)
        self.assertEqual(self.jobs.cleanup_record(key)["outcome"], "succeeded")
        reopened = worker.Jobs(self.path, max_active=3)
        with patch.object(worker, "_cleanup_evidence", return_value=False):
            result = reopened.result(key)
            self.assertEqual((result["status"], result["stdout"], result["exit_code"]),
                             ("running", "", None))
            self.assertIsNone(result["finished_at"])
            signal_unit = Mock()
            self.assertEqual(reopened.cancel(key, execute=signal_unit), "cancel_requested")
            signal_unit.assert_not_called()
            self.assertFalse(reopened.row(key)["cancel_requested"])
            self.age(key)
            self.assertEqual(reopened.reconcile(key, execute=Mock()), "running")
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            result = reopened.result(key)
            self.assertEqual((result["status"], result["stdout"], result["exit_code"]),
                             ("succeeded", "synthetic", 0))
            self.assertEqual(result, reopened.result(key))
            self.assertIsNone(reopened.cleanup_record(key))

    def test_managed_missing_outcome_waits_for_empty_cgroup_and_age(self):
        key = self.submit()
        with self.jobs.connection() as db:
            db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (worker.utcnow(), key))
            db.execute("INSERT INTO job_cleanup (id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       (key, "/synthetic/" + worker.unit_name(key), "boot", "namespace"))
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertEqual(self.jobs.result(key)["status"], "running")
        self.age(key)
        with patch.object(worker, "_cleanup_evidence", return_value=False):
            self.assertEqual(self.jobs.result(key)["status"], "running")
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertEqual(self.jobs.result(key)["status"], "unknown")
            self.assertIsNone(self.jobs.cleanup_record(key))

    def interrupted_managed(self, profile=None, *, boot="boot", group=None):
        key = self.submit() if profile is None else self.submit_profile(profile)
        with self.jobs.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            worker._permit_profile_transition(db, key, True)
            db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?",
                       (worker.utcnow(), key))
            db.execute("INSERT INTO job_cleanup (id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       (key, group or "/synthetic/" + worker.unit_name(key), boot, "namespace"))
            worker._permit_profile_transition(db, key, False)
        return key

    def test_verified_reboot_reconciles_fresh_managed_profiles(self):
        for profile, budget in ((None, 60), ("standard", 300), ("extended", 900)):
            with self.subTest(budget=budget):
                key = self.interrupted_managed(profile)
                self.assertFalse(worker._is_stale(self.jobs.row(key)))
                with patch.object(worker, "_cgroup_identity", return_value=("new-boot", "new-namespace")):
                    if profile == "standard":
                        probe = Mock()
                        self.assertEqual(self.jobs.reconcile(key, execute=probe), "unknown")
                        probe.assert_not_called()
                    receipt = self.jobs.result(key)
                    self.assertEqual((receipt["status"], receipt["exit_code"], receipt["stdout"]),
                                     ("unknown", None, ""))
                    self.assertIsNotNone(receipt["finished_at"])
                    self.assertIsNone(self.jobs.cleanup_record(key))
                    self.assertEqual(self.jobs.reconcile(key, execute=Mock()), "unknown")
                    self.assertEqual(self.jobs.result(key), receipt)
                    duplicate = Mock()
                    self.jobs.submit("gway-001", "true", request_id=key,
                                     experimental_profile=profile, execute=duplicate)
                    duplicate.assert_not_called()

    def test_fresh_unknown_requires_verified_reboot_and_bound_cleanup(self):
        self.jobs.max_active = 5  # Three simultaneous cleanup fixtures use five weighted slots.
        key = self.interrupted_managed("extended")
        root = self.path.parent / "fake-cgroup"
        # Even a removed cgroup on the same boot must wait for the deadline.
        with patch.object(worker, "CGROUP_ROOT", root):
            for identity in (("boot", "namespace"), ("boot", "other"), ("", "namespace")):
                with self.subTest(identity=identity), patch.object(worker, "_cgroup_identity", return_value=identity):
                    self.assertEqual(self.jobs.result(key)["status"], "running")
                    self.assertEqual(self.jobs.reconcile(key, execute=Mock()), "running")
            with patch.object(worker, "_cgroup_identity", side_effect=OSError("unavailable")):
                self.assertEqual(self.jobs.result(key)["status"], "running")
        self.assertIsNotNone(self.jobs.cleanup_record(key))
        missing = self.interrupted_managed(boot="")
        invalid = self.interrupted_managed(group="/unbound")
        with patch.object(worker, "_cgroup_identity", return_value=("new-boot", "namespace")):
            for job in (missing, invalid):
                self.assertEqual(self.jobs.result(job)["status"], "running")
                self.assertIsNotNone(self.jobs.cleanup_record(job))

    def test_reboot_reclaims_capacity_without_touching_fresh_queued_jobs(self):
        # Fill four weighted slots with one ordinary and one extended job.
        self.jobs = worker.Jobs(self.path, max_active=4)
        queued = [self.submit()]
        key = self.interrupted_managed("extended")
        self.assertFalse(worker._is_stale(self.jobs.row(key)))
        with self.assertRaisesRegex(RuntimeError, "executor busy"):
            self.submit()
        with patch.object(worker, "_cgroup_identity", return_value=("new-boot", "namespace")):
            admitted = self.submit()
        self.assertEqual(self.jobs.row(key)["status"], "unknown")
        self.assertIsNone(self.jobs.cleanup_record(key))
        self.assertEqual([self.jobs.row(job)["status"] for job in queued + [admitted]],
                         ["queued"] * 2)
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db), 2)

    def test_reboot_concurrent_stage_wins_over_unknown(self):
        key = self.interrupted_managed("extended")
        evidence = worker._cleanup_evidence

        def stage(job_id, record):
            self.assertTrue(evidence(job_id, record))
            worker._save_outcome(self.jobs, job_id, "succeeded", 0, b"retained", False, managed=True)
            return True

        with patch.object(worker, "_cgroup_identity", return_value=("new-boot", "namespace")), \
                patch.object(worker, "_cleanup_evidence", side_effect=stage):
            result = self.jobs.result(key)
        self.assertEqual((result["status"], result["exit_code"], result["stdout"]),
                         ("succeeded", 0, "retained"))
        self.assertIsNone(self.jobs.cleanup_record(key))
        self.assertEqual(result, self.jobs.result(key))

    def test_reboot_concurrent_unknown_finalizers_publish_once(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        key = self.interrupted_managed("extended")
        barrier = threading.Barrier(4)
        evidence = worker._cleanup_evidence

        def concurrent_evidence(job_id, record):
            confirmed = evidence(job_id, record)
            barrier.wait(timeout=5)
            return confirmed

        with patch.object(worker, "_cgroup_identity", return_value=("new-boot", "namespace")), \
                patch.object(worker, "_cleanup_evidence", side_effect=concurrent_evidence):
            with ThreadPoolExecutor(max_workers=4) as pool:
                published = list(pool.map(lambda _: self.jobs.finalize_cleanup(key), range(4)))
        self.assertEqual(sum(published), 1)
        receipt = self.jobs.result(key)
        self.assertEqual((receipt["status"], receipt["exit_code"]), ("unknown", None))
        self.assertEqual(receipt, self.jobs.result(key))
        self.assertIsNone(self.jobs.cleanup_record(key))

    def test_real_crash_in_each_managed_commit_phase(self):
        # Kill the separate process inside the real SQLite transaction, or
        # immediately after context-manager commit. Reopen in this process.
        script = """
import os, signal, sys
from contextlib import contextmanager, ExitStack
from unittest.mock import patch
from gway_remote import node_exec_worker as w
path, key, phase, when = sys.argv[1:]
j = w.Jobs(path, max_active=3)
original = j.connection
target = ("UPDATE job_cleanup SET outcome=" if phase == "stage"
          else "UPDATE jobs SET status=?, finished_at=?, exit_code=")
class Connection:
    def __init__(self, db):
        self.db = db
        self.hit = False
    def execute(self, sql, *args):
        result = self.db.execute(sql, *args)
        if target in sql:
            self.hit = True
            if when == "before":
                os.kill(os.getpid(), signal.SIGKILL)
        return result
@contextmanager
def fault(**kwargs):
    with original(**kwargs) as db:
        proxy = Connection(db)
        yield proxy
    if proxy.hit and when == "after":
        os.kill(os.getpid(), signal.SIGKILL)
with ExitStack() as patches:
    for name, value in (("Jobs", j), ("require_account", None),
                        ("command_environment", os.environ.copy()),
                        ("_capture_cgroup", ("/synthetic/" + w.unit_name(key), "boot", "namespace")),
                        ("_cleanup_evidence", True)):
        patches.enter_context(patch.object(w, name, return_value=value))
    patches.enter_context(patch.object(j, "connection", side_effect=fault))
    if phase == "stage":
        w.worker(path, key, managed=True)
    else:
        j.finalize_cleanup(key)
"""
        for phase in ("stage", "publish"):
            for when in ("before", "after"):
                with self.subTest(phase=phase, when=when):
                    key = self.submit("printf synthetic")
                    if phase == "publish":
                        self.run_managed(key)
                    proc = subprocess.run([sys.executable, "-c", script, str(self.path),
                                           key, phase, when], capture_output=True,
                                          text=True, timeout=8)
                    self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
                    reopened = worker.Jobs(self.path, max_active=3)
                    with reopened.connection() as db:
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    record = reopened.cleanup_record(key)
                    if phase == "publish" and when == "after":
                        self.assertIsNone(record)
                        self.assertEqual(reopened.result(key)["status"], "succeeded")
                    else:
                        self.assertIsNotNone(record)
                        self.assertEqual(record["outcome"], None if
                                         phase == "stage" and when == "before" else "succeeded")
                        with patch.object(worker, "_cleanup_evidence", return_value=False):
                            self.assertEqual(reopened.result(key)["status"], "running")
                        self.age(key)
                        with patch.object(worker, "_cleanup_evidence", return_value=True):
                            result = reopened.result(key)
                            self.assertEqual(result["status"], "unknown" if
                                             record["outcome"] is None else "succeeded")
                    receipt = reopened.result(key)
                    self.assertEqual(receipt, reopened.result(key))
                    if receipt["status"] == "succeeded":
                        self.assertEqual((receipt["stdout"], receipt["exit_code"]), ("synthetic", 0))
                    duplicate = Mock()
                    reopened.submit("gway-001", "printf synthetic", request_id=key, execute=duplicate)
                    duplicate.assert_not_called()

    def test_bounded_recovery_and_rollback_gate(self):
        key = self.submit("printf synthetic")
        self.run_managed(key)
        self.assertEqual(self.jobs.rollback_ready(),
                         {"ready": False, "active": 1, "cleanup_records": 1})
        self.age(key)
        with patch.object(worker, "_cleanup_evidence", return_value=False) as evidence:
            for _ in range(3):
                result = self.jobs.cleanup_recovery(key)
                self.assertEqual(result, {"status": "running",
                    "cleanup": "pending_evidence_or_outcome",
                    "outcome_staged": True, "capacity_retained": True})
            self.assertEqual(evidence.call_count, 3)
        self.assertFalse(self.jobs.rollback_ready()["ready"])
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertEqual(self.jobs.cleanup_recovery(key),
                             {"status": "succeeded", "cleanup": "confirmed"})
        self.assertEqual(self.jobs.rollback_ready(),
                         {"ready": True, "active": 0, "cleanup_records": 0})
        self.assertEqual(self.jobs.result(key)["stdout"], "synthetic")

    def test_admission_fence_drains_without_losing_receipts(self):
        key = self.submit("printf synthetic")
        token = "a" * 32
        self.jobs.freeze_admission(token)
        with self.assertRaisesRegex(RuntimeError, "admission closed"):
            self.submit()
        with self.assertRaisesRegex(RuntimeError, "not drained"):
            self.jobs.thaw_admission(token)
        self.run_managed(key)
        with patch.object(worker, "_cleanup_evidence", return_value=False):
            self.assertFalse(self.jobs.drain_step(token)["ready"])
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertTrue(self.jobs.drain_step(token)["ready"])
        self.jobs.thaw_admission(token)
        receipt = self.jobs.result(key)
        self.assertEqual((receipt["status"], receipt["stdout"]), ("succeeded", "synthetic"))
        self.assertEqual(self.jobs.row(self.submit())["status"], "queued")

    def test_admission_fence_serializes_with_inflight_writer(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        token = "b" * 32
        entered = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.jobs.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                key = self.key()
                db.execute("INSERT INTO jobs (id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                           (key,"gway-001","true","queued",worker.utcnow()))
                def freeze():
                    entered.set()
                    self.jobs.freeze_admission(token)
                future = pool.submit(freeze)
                self.assertTrue(entered.wait(2))
            future.result(timeout=5)
        self.assertFalse(self.jobs.drain_step(token)["ready"])
        with self.assertRaisesRegex(RuntimeError, "admission closed"):
            self.submit()

    def test_rollback_gate_detects_inconsistent_ledger(self):
        key = self.submit()
        self.run_managed(key)
        with self.jobs.connection() as db:
            # Reproduce a pre-fence corrupted ledger, not a supported write.
            db.execute("DROP TRIGGER job_cleanup_protect_update")
            db.execute("UPDATE jobs SET status='unknown' WHERE id=?", (key,))
        self.assertEqual(self.jobs.cleanup_recovery(key),
                         {"status": "unknown", "cleanup": "ledger_inconsistent"})
        self.assertEqual(self.jobs.rollback_ready(),
                         {"ready": False, "active": 0, "cleanup_records": 1})

    def test_staged_capacity_reclaimed_without_waiting_ninety_seconds(self):
        for _ in range(3):
            key = self.submit()
            self.run_managed(key)
        with patch.object(worker, "_cleanup_evidence", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "executor busy"):
                self.submit()
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            key = self.submit()
            self.assertEqual(self.jobs.row(key)["status"], "queued")

    def test_concurrent_finalizers_publish_one_immutable_receipt(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        key = self.submit("printf synthetic")
        self.run_managed(key)
        barrier = threading.Barrier(4)

        def evidence(*args):
            barrier.wait(timeout=5)
            return True

        with patch.object(worker, "_cleanup_evidence", side_effect=evidence):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: self.jobs.finalize_cleanup(key), range(4)))
        self.assertEqual(sum(results), 1)
        receipt = self.jobs.result(key)
        self.assertEqual((receipt["status"], receipt["stdout"]), ("succeeded", "synthetic"))
        self.assertEqual(receipt, self.jobs.result(key))

    def test_cgroup_evidence_is_bound_and_fails_closed(self):
        key = self.key()
        root = self.path.parent / "fake-cgroup"
        group = "/synthetic/" + worker.unit_name(key)
        path = root / group.lstrip("/")
        path.mkdir(parents=True)
        record = {"cgroup": group, "boot": "boot", "namespace": "namespace"}
        with patch.object(worker, "CGROUP_ROOT", root), patch.object(
                worker, "_cgroup_identity", return_value=("boot", "namespace")):
            events = path / "cgroup.events"
            for data, expected in (("populated 1\n", False), ("populated 0\n", True),
                                   ("populated 0\npopulated 1\n", False), ("invalid", False)):
                events.write_text(data)
                self.assertEqual(worker._cleanup_evidence(key, record), expected)
            events.unlink()
            self.assertFalse(worker._cleanup_evidence(key, record))
            self.assertFalse(worker._cleanup_evidence(key, {**record, "cgroup": "/../" + worker.unit_name(key)}))
            self.assertFalse(worker._cleanup_evidence(key, {**record, "namespace": "other"}))
            path.rmdir()
            self.assertTrue(worker._cleanup_evidence(key, record))

    def test_managed_worker_refuses_unbound_cgroup_before_execution(self):
        key = self.submit()
        with patch.object(worker, "Jobs", return_value=self.jobs), patch.object(
                worker, "_capture_cgroup", side_effect=RuntimeError("unbound")), patch.object(
                worker.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(RuntimeError, "unbound"):
                worker.worker(self.path, key, managed=True)
            launch.assert_not_called()
        self.assertEqual(self.jobs.row(key)["status"], "queued")

    def test_stop_group_kills_term_ignoring_descendant(self):
        child = ("import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                 "print('ready',flush=True);time.sleep(8)")
        parent = ("import subprocess,sys,time;"
                  "p=subprocess.Popen([sys.executable,'-c'," + repr(child) +
                  "],stdout=subprocess.PIPE,text=True);"
                  "assert p.stdout.readline().strip()=='ready';"
                  "print(p.pid,flush=True);time.sleep(8)")
        proc = subprocess.Popen([sys.executable, "-c", parent], start_new_session=True,
                                stdout=subprocess.PIPE, text=True)
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(sel.select(4), "synthetic child readiness timed out")
                pid = int(proc.stdout.readline())
            worker._stop_group(proc)
            deadline = time.monotonic() + 2
            while True:
                try:
                    state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                    alive = state != "Z"
                except (FileNotFoundError, ProcessLookupError):
                    # procfs can lose the process between open and read.
                    alive = False
                if not alive or time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            self.assertFalse(alive, "TERM-ignoring descendant remained live")
        finally:
            # Never signal a reused group ID after the leader was reaped.
            # Every fixture process also has an independent 8s lifetime.
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=2)
            proc.stdout.close()

    def submit_profile(self, profile, command="true"):
        key = self.key()
        self.jobs.submit("gway-001", command, request_id=key, execute=self.launch,
                         experimental_profile=profile)
        return key

    def test_experimental_profiles_persist_and_cannot_be_rebound(self):
        for profile, budget in (("standard", 300), ("extended", 900)):
            with self.subTest(profile=profile):
                key = self.submit_profile(profile)
                argv = self.launch.call_args.args[0]
                self.assertIn("--property=RuntimeMaxSec=" + str(budget + 10), argv)
                self.assertIn("--property=TimeoutStopSec=2s", argv)
                self.assertEqual(self.launch.call_args.kwargs["timeout"], 10)
                reopened = worker.Jobs(self.path, max_active=3)
                self.assertEqual(reopened.row(key)["runtime_seconds"], budget)
                duplicate = Mock()
                self.assertEqual(reopened.submit("gway-001", "true", request_id=key,
                    execute=duplicate, experimental_profile=profile), key)
                duplicate.assert_not_called()
                for other in (None, "extended" if profile == "standard" else "standard"):
                    with self.assertRaisesRegex(ValueError, "runtime profile conflict"):
                        reopened.submit("gway-001", "true", request_id=key,
                            execute=duplicate, experimental_profile=other)
                with reopened.connection() as db:
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "profile immutable"):
                        db.execute("UPDATE job_runtime_profile SET seconds=300 WHERE id=?", (key,))
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "profile-aware executor"):
                        db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
                with self.assertRaisesRegex(RuntimeError, "requires managed cgroup"):
                    self.run_worker(key)
                self.run_managed(key)
                with patch.object(worker, "_cleanup_evidence", return_value=True):
                    self.assertEqual(reopened.result(key)["status"], "succeeded")
        with self.assertRaisesRegex(ValueError, "unsupported experimental"):
            self.submit_profile("arbitrary")
        with self.assertRaisesRegex(PermissionError, "health probes"):
            self.jobs.submit("gway-001", "true", experimental_profile="extended",
                             health_probe=True, execute=Mock())
        self.assertEqual(worker.JOB_TIMEOUT, 60)

    def test_experimental_profiles_reconcile_using_reserved_budget(self):
        for profile, budget in (("standard", 300), ("extended", 900)):
            key = self.submit_profile(profile)
            inactive = Mock(return_value=types.SimpleNamespace(stdout="inactive"))
            with self.jobs.connection() as db:
                db.execute("UPDATE jobs SET created_at=? WHERE id=?", (
                    (datetime.now(timezone.utc)-timedelta(seconds=budget-1)).isoformat(), key))
            self.assertEqual(self.jobs.reconcile(key, execute=inactive), "queued")
            inactive.assert_not_called()
            with self.jobs.connection() as db:
                db.execute("UPDATE jobs SET created_at=? WHERE id=?", (
                    (datetime.now(timezone.utc)-timedelta(seconds=budget+31)).isoformat(), key))
            self.assertEqual(self.jobs.reconcile(key, execute=inactive), "unknown")
            inactive.assert_called_once()
            self.assertEqual(worker.Jobs(self.path,max_active=3).row(key)["runtime_seconds"], budget)

    def test_experimental_profiles_capacity_cancel_and_drain(self):
        long = self.submit_profile("extended")
        self.jobs.max_active = 4
        ordinary = self.submit()
        self.assertEqual(self.jobs.drain_budget(), 940)
        with self.assertRaisesRegex(RuntimeError, "capacity"):
            self.submit_profile("extended")
        token = "f" * 32
        self.jobs.freeze_admission(token)
        for key in (long, ordinary):
            self.jobs.cancel(key, execute=Mock())
            self.assertEqual(self.run_managed(key), 0)
            self.assertEqual(self.jobs.result(key)["status"], "cancelled")
        self.assertEqual(self.jobs.drain_budget(), 100)
        self.assertTrue(self.jobs.drain_step(token)["ready"])
        self.jobs.thaw_admission(token)
        self.assertEqual(self.jobs.row(self.submit())["status"], "queued")

    def test_experimental_active_cancel_retains_capacity_until_cleanup(self):
        from concurrent.futures import ThreadPoolExecutor
        key = self.submit_profile("extended", "sleep 8")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.run_managed, key)
            deadline = time.monotonic() + 3
            while self.jobs.row(key)["status"] == "queued" and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(self.jobs.row(key)["status"], "running")
            self.assertEqual(self.jobs.cancel(key, execute=Mock()), "cancel_requested")
            future.result(timeout=5)
        self.assertEqual(self.jobs.cleanup_record(key)["outcome"], "cancelled")
        with patch.object(worker, "_cleanup_evidence", return_value=False):
            self.assertEqual(self.jobs.result(key)["status"], "running")
            self.assertEqual(self.jobs.drain_budget(), 940)
            self.assertFalse(self.jobs.rollback_ready()["ready"])
            with self.jobs.connection() as db:
                self.assertEqual(self.jobs.active_slots(db),3)
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            result = self.jobs.result(key)
            self.assertEqual((result["status"], result["exit_code"]), ("cancelled", None))
            self.assertEqual(result, self.jobs.result(key))
        self.assertTrue(self.jobs.rollback_ready()["ready"])
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),0)

    def test_experimental_uncertain_launch_and_tombstone_bind_budget(self):
        key = self.key()
        with self.assertRaisesRegex(RuntimeError, "launch timeout"):
            self.jobs.submit("gway-001", "true", request_id=key, experimental_profile="extended",
                             execute=Mock(side_effect=subprocess.TimeoutExpired("systemd-run", 10)))
        reopened = worker.Jobs(self.path, max_active=3)
        self.assertEqual(reopened.row(key)["status"], "queued")
        self.assertEqual(reopened.row(key)["runtime_seconds"], 900)
        self.jobs.submit("gway-001", "true", request_id=key, experimental_profile="extended",
                         execute=Mock(side_effect=AssertionError("replayed")))
        self.run_managed(key)
        with patch.object(worker, "_cleanup_evidence", return_value=True):
            self.assertEqual(reopened.result(key)["status"], "succeeded")
        with patch.object(worker, "MAX_HISTORY", 1):
            self.submit()
        self.assertFalse(reopened.result(key)["result_available"])
        reopened.submit("gway-001", "true", request_id=key, experimental_profile="extended",
                        execute=Mock(side_effect=AssertionError("replayed tombstone")))
        with self.assertRaisesRegex(ValueError, "runtime profile conflict"):
            reopened.submit("gway-001", "true", request_id=key, experimental_profile="standard",
                            execute=Mock())

    def test_experimental_managed_deadline_boundaries(self):
        for profile, budget in (("standard", 300), ("extended", 900)):
            for delta, expected in ((-1, "succeeded"), (0, "timed_out"), (1, "timed_out")):
                with self.subTest(profile=profile, delta=delta):
                    key = self.submit_profile(profile)
                    clock = types.SimpleNamespace(now=0.0)
                    proc = Mock()
                    proc.returncode = None
                    selector = Mock()
                    duration = budget + delta

                    def select(timeout):
                        clock.now = min(clock.now + timeout, duration)
                        return [True] if clock.now >= duration else []

                    selector.select.side_effect = select
                    fake_time = types.SimpleNamespace(
                        monotonic=lambda: clock.now,
                        sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))
                    with ExitStack() as patches:
                        # The runtime comes from the persisted reservation, NOT
                        # from a globally patched timeout or profile lookup.
                        patches.enter_context(patch.object(worker, "time", fake_time))
                        patches.enter_context(patch.object(worker.subprocess, "Popen", return_value=proc))
                        patches.enter_context(patch.object(selectors, "DefaultSelector", return_value=selector))
                        patches.enter_context(patch.object(worker.os, "read", return_value=b""))
                        patches.enter_context(patch.object(worker, "_leader_exited", return_value=True))
                        stop = patches.enter_context(patch.object(worker, "_stop_group"))
                        finish = patches.enter_context(patch.object(worker, "_kill_group_and_wait", return_value=0))
                        # Avoid thousands of real SQLite reads in virtual time;
                        # reservation and both durable phases are still real.
                        patches.enter_context(patch.object(
                            self.jobs, "cancellation_requested", return_value=False))
                        self.run_managed(key)
                    record = self.jobs.cleanup_record(key)
                    self.assertEqual(record["outcome"], expected)
                    with patch.object(worker, "_cleanup_evidence", return_value=False):
                        self.assertEqual(self.jobs.result(key)["status"], "running")
                    with patch.object(worker, "_cleanup_evidence", return_value=True):
                        self.assertEqual(self.jobs.result(key)["status"], expected)
                    self.assertEqual(stop.call_count, int(expected == "timed_out"))
                    self.assertEqual(finish.call_count, int(expected == "succeeded"))

    def test_virtual_runtime_profiles(self):
        self.assertEqual(worker.JOB_TIMEOUT, 60)
        for budget, duration, expected in ((60, 59, "succeeded"), (60, 60, "timed_out"),
                                          (60, 61, "timed_out"), (300, 299, "succeeded"),
                                          (300, 300, "timed_out"), (300, 301, "timed_out")):
            with self.subTest(budget=budget, duration=duration):
                key = self.submit()
                clock = types.SimpleNamespace(now=0.0)
                proc = Mock()
                proc.returncode = None
                selector = Mock()

                def select(timeout):
                    clock.now = min(clock.now + timeout, duration)
                    return [True] if clock.now >= duration else []

                selector.select.side_effect = select
                fake_time = types.SimpleNamespace(
                    monotonic=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))
                with ExitStack() as patches:
                    patches.enter_context(patch.object(worker, "JOB_TIMEOUT", budget))
                    patches.enter_context(patch.object(worker, "time", fake_time))
                    patches.enter_context(patch.object(worker.subprocess, "Popen", return_value=proc))
                    patches.enter_context(patch.object(selectors, "DefaultSelector", return_value=selector))
                    patches.enter_context(patch.object(worker.os, "read", return_value=b""))
                    patches.enter_context(patch.object(worker, "_leader_exited", return_value=True))
                    stop = patches.enter_context(patch.object(worker, "_stop_group"))
                    finish = patches.enter_context(patch.object(worker, "_kill_group_and_wait", return_value=0))
                    self.run_worker(key)
                self.assertEqual(self.jobs.result(key)["status"], expected)
                self.assertEqual(stop.call_count, int(expected == "timed_out"))
                self.assertEqual(finish.call_count, int(expected == "succeeded"))
        self.assertEqual(worker.JOB_TIMEOUT, 60)


if __name__ == "__main__":
    unittest.main()
