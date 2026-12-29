"""Private socket with real executor transaction, kernel locks and cleanup."""
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import os
import json
from pathlib import Path
from types import SimpleNamespace
import signal
import socket
import threading
import time
import unittest
from unittest.mock import patch

from tests.support.legacy_box import box_rehearsal as r
from tests.core import test_box_capture_scope as fixture


class Rehearsal(unittest.TestCase):
    def setUp(self):
        case = self.case = fixture.CaptureTests("test_both_modes")
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.bind(case)

    def bind(self, case):
        self.case = case
        case.jobs.thaw_admission(case.token)
        case.jobs = r.existing_jobs(fixture.identity(case.jobs.path), case.jobs.path, max_active=1)
        case.review["selection_sha256"] = "f"*64
        case.plan["review_sha256"] = r.digest(case.review)
        auth = case.auth
        self.spec = dict(node=auth.node, uid=auth.uid, boot=auth.boot, selection="f"*64,
                         policy=auth.policy_sha256, registry=auth.registry_sha256,
                         ledger=auth.ledger_id, broker=auth.broker_id, publication=auth.publication_id,
                         writers=[dict(asdict(w), lock=str(w.lock) if w.lock else None) for w in case.rows])
        home = case.state.parent
        lock = home / ".local/state/maintenance.lock"
        lock.parent.mkdir(parents=True, mode=0o700)
        lock.touch(mode=0o600)
        self.spec["writers"].append(dict(operation="installation", resource="@base", kind="publish",
                                         lock=str(lock), identity=fixture.identity(lock)))
        operator = lock.parent / "gway-remote/deploy.lock"
        operator.parent.mkdir(mode=0o700)
        operator.touch(mode=0o600)
        self.spec["writers"].append(dict(operation="operator-deployment", resource="@base", kind="publish",
                                         lock=str(operator), identity=fixture.identity(operator)))
        account = patch.object(r.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home)))
        account.start()
        self.addCleanup(account.stop)
        old = signal.signal(signal.SIGALRM, r.deadline)
        self.addCleanup(signal.signal, signal.SIGALRM, old)

    def pair(self, verify, seconds=5):
        with self.session(verify, seconds) as (message, exchange):
            r.exercise(message, self.case.jobs, exchange)

    @contextmanager
    def session(self, verify, seconds=5):
        case = self.case
        errors = []
        message = [self.spec, case.review, case.plan, time.monotonic_ns()+int(seconds*1e9)]
        parent, child = socket.socketpair()
        with parent, child:
            def supervise():
                try:
                    with parent, parent.makefile("rwb") as channel:
                        r.supervise(channel, message, verify)
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(target=supervise)
            thread.start()
            try:
                with child, child.makefile("rwb") as channel:
                    def exchange(nonce):
                        r.send(channel, nonce)
                        return r.receive(channel)

                    yield r.receive(channel), exchange
                    r.send(channel, "released")
            finally:
                thread.join(3)
                self.assertFalse(thread.is_alive())
        if errors:
            raise errors[0]

    def free(self):
        jobs = self.case.jobs
        self.assertTrue(jobs.try_freeze_idle_for_maintenance(self.case.token))
        jobs.thaw_admission(self.case.token)

    def test_must_hold_exact_operator_description(self):
        lock = self.spec["writers"][-1]["lock"]
        with open(lock, "rb") as fd:
            with self.assertRaisesRegex(ValueError, "capture-lock-lost"), self.session(
                    lambda: self.spec["writers"]) as (message, exchange):
                with r.held_observation(message, self.case.jobs, exchange, operator_fd=fd.fileno()):
                    self.fail("borrowed unlocked operator descriptor")
            self.free()
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "capture-lock-lost"), self.session(
                    lambda: self.spec["writers"]) as (message, exchange):
                with r.held_observation(message, self.case.jobs, exchange, operator_fd=fd.fileno()) as check:
                    check()
                    fcntl.flock(fd, fcntl.LOCK_UN)
            self.free()

    def test_success(self):
        for mode in ("manual", "scheduled"):
            self.case.review["mode"] = mode
            self.case.plan["review_sha256"] = r.digest(self.case.review)
            observed = []

            def verify():
                self.assertFalse(self.case.jobs.try_freeze_idle_for_maintenance(self.case.token))
                with self.assertRaises(BlockingIOError):
                    fixture.broker._provider_lock(self.case.state)
                with open(self.spec["writers"][-1]["lock"], "rb") as deploy:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(deploy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                observed.append(True)
                return self.spec["writers"]

            self.pair(verify)
            self.assertEqual(len(observed), 3)
            self.free()

    def test_disconnect_timeout_pending(self):
        def interrupt():
            raise OSError

        with self.assertRaises(ValueError):
            self.pair(interrupt)
        self.free()
        with self.assertRaises(TimeoutError):
            self.pair(lambda: time.sleep(.4), .2)
        self.free()
        marker = self.case.state / fixture.broker.PENDING
        marker.write_bytes(b"unresolved")
        with self.assertRaises(ValueError):
            self.pair(lambda: None)
        self.assertEqual(marker.read_bytes(), b"unresolved")
        self.free()

    def test_foreign_freeze_and_rebinding(self):
        case = self.case
        self.assertTrue(case.jobs.try_freeze_idle_for_maintenance(case.token))
        with self.assertRaises(RuntimeError):
            self.pair(lambda: None)
        self.assertTrue(case.jobs.maintenance_gate_idle(case.token))
        case.jobs.thaw_admission(case.token)
        for key in ("boot", "selection", "policy", "registry", "ledger", "publication"):
            with patch.dict(self.spec, {key: "0"*64}), self.assertRaises(ValueError):
                self.pair(lambda: None)
            self.free()

    def test_mismatched_independent_writers(self):
        with self.assertRaises(ValueError):
            self.pair(lambda: self.spec["writers"][:-1])
        self.free()

    def test_maintenance_uncertainty(self):
        marker = Path(self.spec["writers"][-2]["lock"]).with_name("maintenance.uncertain")
        marker.touch()
        with self.assertRaises(ValueError):
            self.pair(lambda: None)
        self.free()
        self.assertTrue(marker.exists())

    def test_no_migration_on_missing_schema(self):
        import sqlite3
        db = sqlite3.connect(self.case.jobs.path)
        try:
            db.execute("DROP TABLE gway_exec_schema_stamp")
            db.commit()
            with self.assertRaises(sqlite3.OperationalError):
                self.pair(lambda: None)
            self.assertFalse(db.execute("SELECT 1 FROM job_admission_gate").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='gway_exec_schema_stamp'").fetchone())
        finally:
            db.close()

    def test_reject_mismatched_inventory(self):
        spec = json.loads(json.dumps(dict(self.spec, system_units=[], effects=[])))
        record = {key: spec[key] for key in
                  ("node", "boot", "uid", "registry", "writers", "system_units", "effects")}
        record["writers"] = record["writers"][:-1]
        data = json.dumps(record).encode()
        spec.update(inventory_path="/absent", inventory_sha256=r.sha(data))
        with patch.object(r, "protected", return_value=data), patch.object(r, "effects") as observe:
            with self.assertRaises(ValueError):
                r.inventory(spec)
            observe.assert_not_called()

    def test_no_borrowed_external_evidence(self):
        op = "publisher:agentops"
        spec = dict(self.spec, system_units=[], writers=[
            dict(operation=op, lock="one", resource="@base", kind="publish", identity=[1, 2]),
            dict(operation="outside", lock="two", resource="@base", kind="mutate", identity=[1, 3])])
        producer = dict(method="owner-release-v1", operations=[op], external="outside",
                        sequence=dict(generation="d"*64, events=2, identity=[1, 4], tip="e"*64))
        source = dict(operations=["outside"], generation="a"*64, high_water=1, roles=[
            "direct_install", "ansible", "publication", "activation", "rollback", "build",
            "prune", "quarantine", "manager", "external_workspace"])
        data = {}
        for kind in ("intent", "settled"):
            path = self.case.state / kind
            data[path] = json.dumps(dict(generation=source["generation"], kind=kind,
                entries=[[1, "publication", "b"*64, "c"*64]]),
                sort_keys=True, separators=(",", ":")).encode()
            source[kind] = dict(path=str(path), sha256=r.sha(data[path]))
        spec["effects"] = [producer, source]
        with patch.object(r, "protected", side_effect=data.__getitem__):
            r.effects(spec)
            with patch.dict(producer, external=op), self.assertRaises(ValueError):
                r.effects(spec)
            with patch.dict(spec["writers"][1], identity=[1, 2]), self.assertRaises(ValueError):
                r.effects(spec)
            with patch.dict(source, roles=["publication"]), self.assertRaises(ValueError):
                r.effects(spec)

    def test_root_publication_hold(self):
        registry = self.case.state.parent / "registry"
        registry.mkdir(mode=0o700)
        revision = "a"*40
        raw = b"fixture"
        receipt = json.dumps(dict(schema=1, revision=revision, nonce="0"*32,
                                  directory=fixture.identity(registry), manifest_sha256=r.sha(raw))).encode()
        with patch.object(r, "protected", return_value=receipt):
            with r.publication_hold(registry, os.geteuid()) as verify:
                verify(raw, revision)
                with self.assertRaises(ValueError):
                    verify(raw + b"changed", revision)
                fd = os.open(registry, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
            (registry / ".agentops-publication-pending-x").touch()
            with r.publication_hold(registry, os.geteuid()) as verify, self.assertRaises(ValueError):
                verify(raw, revision)

    def test_external_effects(self):
        spec = dict(self.spec, system_units=[])
        source = dict(operations=[w["operation"] for w in self.spec["writers"] if w["lock"]],
                      generation="a"*64, roles=["publication"], high_water=1)
        spec["effects"] = [source]
        for kind in ("intent", "settled"):
            data = json.dumps(dict(generation=source["generation"], kind=kind,
                                   entries=[[1, "publication", "b"*64, "c"*64]]),
                              sort_keys=True, separators=(",", ":")).encode()
            path = self.case.state / kind
            path.write_bytes(data)
            source[kind] = dict(path=str(path), sha256=r.sha(data))
        with patch.object(r, "protected", side_effect=lambda path: path.read_bytes()):
            r.effects(spec)
            with patch.dict(spec, system_units=["fixture.service"]), patch.object(r.subprocess, "run") as run:
                response = b"LoadState=loaded\nActiveState=inactive\nJob=0\nControlGroup=\n"
                run.return_value.stdout = response
                r.effects(spec)
                for job in (b"13", b"", b"unknown"):
                    run.return_value.stdout = response.replace(b"Job=0", b"Job=" + job)
                    with self.assertRaises(ValueError):
                        r.effects(spec)
            self.assertEqual(len(source["operations"]), len(spec["writers"]) - 2)
            with patch.dict(source, high_water=2), self.assertRaises(ValueError):
                r.effects(spec)
            with patch.dict(source, operations=source["operations"][:-1]), self.assertRaises(ValueError):
                r.effects(spec)
            (self.case.state / "settled").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                r.effects(spec)
