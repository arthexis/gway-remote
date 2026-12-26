"""Disposable writer contracts with real broker transitions, Jobs, flocks and WAL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from gway_remote.mcp_source_registry import SourceRegistration
from tests.support.legacy_box import box_capture_scope as scope
from gway_remote import mcp_deployment_broker as broker


def identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.state = root / "broker"
        self.state.mkdir(mode=0o700)
        selected = patch.object(broker, "STATE_DIR", self.state)
        selected.start()
        self.addCleanup(selected.stop)
        from tests.support.legacy_box.worker import Jobs
        self.jobs = Jobs(root / "jobs.sqlite3")
        self.token = "c"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(self.token))
        self.jobs.path.chmod(0o600)
        self.lock = root / "publication"
        self.schema = root / "schema"
        publication = self.state / broker.LOCK_NAME
        for path in (self.lock, self.schema, publication):
            path.touch(mode=0o600)
        self.sources = [SourceRegistration("demo", "a"*40, "/demo", ("/demo",), "owner", True)]
        registry = patch.object(scope, "discover_installed_providers", return_value=self.sources)
        registry.start()
        self.addCleanup(registry.stop)
        self.rows = (
            scope.Writer("publisher:demo", "@base", "publish", self.lock, identity(self.lock)),
            scope.Writer("schema", "db", "schema", self.schema, identity(self.schema)),
            scope.Writer("read", "db", "read", None, None),
            scope.Writer("append", "db", "sqlite-dml", None, None),
        )
        self.effects = ()
        self.review = dict(box_id=os.uname().nodename.split(".")[0], policy_sha256="a"*64, mode="manual")
        self.plan = dict(review_sha256=scope.digest(self.review), backup_admitted=False,
                         base=dict(strategy="local-system-v1", required=["package-and-publication-exclusion"]),
                         groups={"store": dict(requires=[], system_review=False, members={
                             "db": dict(method="sqlite", proof="native-backup-restore")})})
        self.auth = scope.Authority(self.review["box_id"], os.geteuid(),
            Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            scope.digest([scope.asdict(self.sources[0])]), self.review["policy_sha256"],
            scope.digest(self.plan), self.jobs.path, identity(self.jobs.path), identity(self.state),
            identity(publication), self.rows, time.monotonic_ns()+30_000_000_000)

    def witness(self, challenge):
        return challenge, self.auth.requirements_sha256, self.rows, self.effects

    def hold(self):
        return scope.reserve(self.auth, self.review, self.plan, jobs=self.jobs,
                             token=self.token, witness=self.witness)

    def test_both_modes(self):
        for mode in ("manual", "scheduled"):
            self.review["mode"] = mode
            self.plan["review_sha256"] = scope.digest(self.review)
            self.auth = replace(self.auth, requirements_sha256=scope.digest(self.plan))
            with self.hold() as check, ThreadPoolExecutor(2) as pool:
                with self.assertRaises(BlockingIOError):
                    pool.submit(broker.worker, "demo", "e"*32, state_dir=self.state).result(3)
                with self.assertRaises(BlockingIOError):
                    broker._provider_lock(self.state)
                for path in (self.lock, self.schema):
                    with path.open() as other, self.assertRaises(BlockingIOError):
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                check()
            with self.assertRaises(ValueError):
                check()
            self.assertTrue(self.jobs.maintenance_gate_idle(self.token))

    def test_wal_dml_and_read(self):
        path = self.state.parent / "app.db"
        with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(":memory:")) as copy:
            db.execute("pragma journal_mode=wal")
            db.execute("create table data(n)")
            with self.hold() as check, closing(sqlite3.connect(path)) as writer:
                writer.execute("insert into data values(42)")
                writer.commit()
                db.backup(copy)
                check()
            self.assertEqual(copy.execute("select n from data").fetchone(), (42,))

    def test_partial_inventory_and_pending_effects(self):
        for bad in (None, ("rollback",), ("queued",), ("unknown",)):
            self.effects = bad
            with self.assertRaises(ValueError), self.hold():
                self.fail()
        self.effects = ()
        self.rows = self.rows[:-1]
        with self.assertRaises(ValueError), self.hold():
            self.fail()

    def test_busy_and_interrupted(self):
        with self.lock.open() as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError), self.hold():
                self.fail()
        with self.assertRaises(InterruptedError), self.hold():
            raise InterruptedError
        with self.hold():
            pass
        self.assertTrue(self.jobs.maintenance_gate_idle(self.token))

    def test_pending_during_exit_and_restart(self):
        marker = self.state / broker.PENDING
        with self.assertRaisesRegex(ValueError, "publication-pending"), self.hold():
            marker.touch()
        with self.assertRaisesRegex(ValueError, "publication-pending"), self.hold():
            self.fail()
        self.assertTrue(marker.exists())

    def test_replacement_and_latched_failure(self):
        with self.assertRaisesRegex(ValueError, "expired"), self.hold() as check:
            self.lock.rename(self.lock.with_suffix(".old"))
            self.lock.touch(mode=0o600)
            with self.assertRaisesRegex(ValueError, "identity"):
                check()

    def test_binding_drift(self):
        for change in (dict(node="elsewhere"), dict(boot="previous"), dict(policy_sha256="b"*64),
                       dict(deadline_ns=0), dict(writers=self.rows[1:])):
            original = self.auth
            self.auth = replace(original, **change)
            with self.assertRaises(ValueError), self.hold():
                self.fail()
            self.auth = original

    def test_coupled_or_uncovered_write_cannot_claim_native_compatibility(self):
        self.plan["groups"]["store"]["system_review"] = True
        self.auth = replace(self.auth, requirements_sha256=scope.digest(self.plan))
        with self.assertRaisesRegex(ValueError, "unknown-conflict"), self.hold():
            self.fail()

    def test_unmapped_provider_and_registry_drift(self):
        with self.assertRaisesRegex(ValueError, "registry-changed"), self.hold():
            self.sources[0] = replace(self.sources[0], revision="b"*40)
        self.sources.append(replace(self.sources[0], source_id="other"))
        with self.assertRaisesRegex(ValueError, "unmapped-provider"), self.hold():
            self.fail()

    def test_native_publisher_cannot_substitute_unrelated_lock(self):
        self.rows += (replace(self.rows[0], operation="publisher:repo"),)
        self.auth = replace(self.auth, writers=self.rows)
        with self.assertRaisesRegex(ValueError, "wrong-native-lock"), self.hold():
            self.fail()

    def test_broker_run_cannot_enter_during_capture(self):
        runner = self.state.parent / "runner"
        runner.write_text("#!/bin/sh\nexit 1\n")
        runner.chmod(0o700)
        declaration = dict(checkout=str(self.state.parent), runner=str(runner), revision="a"*40)
        with self.hold(), self.assertRaises(BlockingIOError):
            broker.run("demo", request_id="b"*32, state_dir=self.state,
                       resolve=lambda _: declaration, jobs=self.jobs)

    def test_native_ledger_of_interrupted_publication_is_preserved(self):
        from types import SimpleNamespace
        home = self.state.parent
        with patch.object(scope.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))), \
             patch.object(Path, "home", return_value=home):
            path = home / scope.NATIVE["publisher:repo"]
            path.parent.mkdir(mode=0o700, parents=True)
            path.touch(mode=0o600)
            self.rows += (replace(self.rows[0], operation="publisher:repo",
                                  lock=path, identity=identity(path)),)
            self.auth = replace(self.auth, writers=self.rows)
            marker = path.parent / ".deploy.pending"
            with self.assertRaisesRegex(ValueError, "publication-pending"), self.hold():
                marker.write_bytes(b"unfinished")
            with self.assertRaisesRegex(ValueError, "publication-pending"), self.hold():
                self.fail()
            self.assertEqual(marker.read_bytes(), b"unfinished")
