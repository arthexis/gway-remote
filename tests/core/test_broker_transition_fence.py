"""Disposable cooperation contract. No live adapter, admission or historical inference."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from gway_remote import mcp_deployment_broker as broker


@contextmanager
def coverage_fixture(state, jobs, token, expected, observe):
    """Control the complete synthetic writer set while sampling its owners.

    The caller supplies an independent reviewed mapping from (owner, writer)
    to an existing lock and its original stat. The fake owner surface reports
    its full mapping to outstanding effects. Empty tuples mean observed clear.
    This cannot discover unregistered producers or fence old binaries.
    """
    if not expected or not jobs.maintenance_gate_idle(token):
        raise ValueError("missing scope")
    bindings = dict(expected)
    with ExitStack() as stack:
        directory = stack.enter_context(broker._transition_scope(state, exclusive=True))
        held = {}
        for key, (path, original) in sorted(bindings.items()):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077
                    or not os.path.samestat(info, original)
                    or any(os.path.samestat(info, os.fstat(other)) for other in held.values())):
                raise ValueError("unsafe or duplicate lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held[key] = fd

        def verify():
            directory()
            if not jobs.maintenance_gate_idle(token) or os.path.lexists(state / broker.PENDING):
                raise ValueError("gate lost or cleanup pending")
            for key, fd in held.items():
                path, original = bindings[key]
                if (not os.path.samestat(original, os.fstat(fd))
                        or path.lstat() != original):
                    raise ValueError("writer identity changed")

        def check():
            verify()
            actual = observe()
            if (type(actual) is not dict or actual.keys() != bindings.keys()
                    or any(type(effects) is not tuple or effects for effects in actual.values())):
                raise ValueError("unknown writer or outstanding effects")
            verify()

        check()
        yield check
        check()


class TransitionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state = root / "broker"
        self.state.mkdir(mode=0o700)
        self.jobs = broker.Jobs(root / "jobs.sqlite3")
        self.token = "b"*32
        self.rid = "c"*32
        self.runner = root / "deploy.sh"
        self.runner.write_text("fixture only")
        self.runner.chmod(0o700)
        declaration = dict(checkout=str(root), runner=str(self.runner), revision="a"*40)
        self.opts = dict(state_dir=self.state, resolve=lambda _: declaration, jobs=self.jobs)
        with patch.object(broker, "_require_current_package"):
            broker.accept("demo", self.rid, expected_revision="a"*40,
                          spawn=lambda *a, **kw: None, **self.opts)
        self.receipt = self.state / ("request-" + self.rid + ".json")
        self.original = self.receipt.read_bytes()
        self.assertEqual(json.loads(self.original)["state"], "accepted")
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(self.token))
        self.expected = {}
        for writer in ("installer", "detached"):
            path = root / writer
            path.touch(mode=0o600)
            self.expected["demo", writer] = (path, path.stat())
        self.actual = dict.fromkeys(self.expected, ())

    def scope(self):
        return coverage_fixture(self.state, self.jobs, self.token, self.expected, lambda: self.actual)

    def start(self):
        return broker.worker("demo", self.rid, **self.opts)

    def test_delayed_workers_cannot_claim_or_mutate_under_exclusion(self):
        with self.scope() as check, ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(self.start) for _ in range(8)]
            for future in futures:
                with self.assertRaises(BlockingIOError):
                    future.result(timeout=5)
            check()
            self.assertFalse(broker.maintenance_broker_idle(
                self.token, jobs=self.jobs, state_dir=self.state))
            self.assertEqual(list(self.state.iterdir()), [self.receipt])
            self.assertEqual(self.receipt.read_bytes(), self.original)
        with self.assertRaises(RuntimeError):
            check()

    def test_worker_already_inside_blocks_exclusion_through_unwind(self):
        entered, release = threading.Event(), threading.Event()

        def paused(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            raise RuntimeError("interrupted")

        with patch.object(broker, "_run_worker", side_effect=paused), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.start)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(BlockingIOError), self.scope():
                    self.fail("worker active")
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                future.result(timeout=5)
        with self.scope() as check:
            check()

    def test_unknown_owner_writer_missing_and_uncertain_effects(self):
        key = ("demo", "installer")
        clear = self.actual
        for evidence in (None, {}, {key: ()}, {**clear, ("unknown", "extra"): ()},
                         {**clear, ("demo", "external"): ()},
                         *({**clear, key: value} for value in
                           (None, False, ("activation",), ("rollback",), ("cleanup",)))):
            self.actual = evidence
            with self.subTest(evidence=evidence), self.assertRaises(ValueError), self.scope():
                self.fail("incomplete evidence")
        self.actual = clear
        with self.assertRaises(ValueError), self.scope():
            self.actual[key] = ("pending",)

    def test_provider_lock_contention_in_both_directions(self):
        path, _ = self.expected["demo", "detached"]
        with path.open() as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError), self.scope():
                self.fail("writer active")
        with self.scope(), path.open() as other, self.assertRaises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lost_gate_pending_and_replaced_bindings(self):
        pending = self.state / broker.PENDING
        with self.assertRaises(ValueError), self.scope():
            pending.touch()
        pending.unlink()
        with self.assertRaises(ValueError), self.scope():
            self.jobs.thaw_admission(self.token)
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(self.token))
        with self.assertRaises(ValueError), self.scope():
            path, _ = self.expected["demo", "installer"]
            path.rename(path.with_suffix(".old"))
            path.touch(mode=0o600)

    def test_directory_replacement_invalidates_held_scope(self):
        with self.assertRaises(PermissionError), self.scope():
            self.state.rename(self.state.with_suffix(".old"))
            self.state.mkdir(mode=0o700)
