"""Interrupt real SQLite gate commits in a disposable supervised preparation."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.agentops_coordination import Ledger
from gway_remote.release_artifacts import manifest_bytes
from gway_remote.watchtower_exec_transport import RequestLedger
from gway_remote.watchtower_exec_update_gate import failure_report, transition_all

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("prepared_stager", ROOT / "scripts/stage-mcp-runtime.py")
stage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage)


class Interrupted(BaseException):
    """Simulate loss of the helper after commit but before acknowledgement."""


class AuxiliaryInspectionTests(unittest.TestCase):
    token = "a" * 32

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private #1.sqlite3"
        self.ledger = Ledger(self.path, epoch="b" * 32, members=["gway-001"])
        self.ledger.initialize(["c" * 64])

    def test_fresh_owner_neither_migrates_nor_takes_writer_lock(self):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
                self.assertEqual(self.ledger.transition_gate("owner", self.token),
                                 {"ready": True, "frozen": False})
                self.assertEqual(connect.call_args.args[0], self.path.resolve().as_uri() + "?mode=ro")
                self.assertTrue(connect.call_args.kwargs["uri"])
            with self.assertRaises(ValueError):
                self.ledger.transition_gate("status", self.token)
        self.assertEqual(self.path.read_bytes(), before)

    def test_frozen_observation_and_wrong_token_preserve_bytes(self):
        self.ledger.transition_gate("freeze", self.token)
        before = self.path.read_bytes()
        for operation in ("owner", "status"):
            self.assertEqual(self.ledger.transition_gate(operation, self.token),
                             {"ready": True, "frozen": True})
            with self.assertRaises(ValueError):
                self.ledger.transition_gate(operation, "d" * 32)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.ledger.transition_gate("thaw", self.token)["ready"])

    def test_busy_quota_and_uncommitted_release_still_block_freeze(self):
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO quota_probes(identity,account,node,token,state) "
                       "VALUES (?,?,?,?,'reserved')", ("e"*64, "fixture", "gway-001", "f"*32))
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("UPDATE quota_probes SET state='released'")
            self.assertEqual(self.ledger.transition_gate("owner", self.token),
                             {"ready": False, "frozen": False})
        self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.ledger.transition_gate("freeze", self.token)

    def test_incomplete_fence_fails_closed_without_repair(self):
        self.ledger.transition_gate("freeze", self.token)
        with self.ledger.transaction() as db:
            db.execute("DROP TRIGGER quota_probes_transition_closed")
        before = self.path.read_bytes()
        for operation in ("owner", "status"):
            with self.assertRaises(ValueError):
                self.ledger.transition_gate(operation, self.token)
        self.assertEqual(self.path.read_bytes(), before)

    def test_read_only_inspection_observes_committed_wal_reservation(self):
        with closing(sqlite3.connect(self.path)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO reservations(identity,state,created_at) VALUES (?,?,?)",
                           ("e" * 64, "reserved", "fixture"))
            writer.commit()
            version = writer.execute("PRAGMA data_version").fetchone()
            self.assertEqual(self.ledger.transition_gate("owner", self.token),
                             {"ready": False, "frozen": False})
            self.assertEqual(writer.execute("PRAGMA data_version").fetchone(), version)

    def test_foreign_membership_and_missing_database_fail_closed(self):
        foreign = Ledger(self.path, epoch="b"*32, members=["gway-002"])
        with self.assertRaises(ValueError):
            foreign.transition_gate("owner", self.token)
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.ledger.transition_gate("owner", self.token)
        self.assertFalse(self.path.exists())


class PreparedRecoveryTests(unittest.TestCase):
    previous, target, token = "a" * 40, "b" * 40, "c" * 32
    request = "1" * 32
    names = ("coordination", "coordination_canary")

    def reopen(self):
        self.primary = RequestLedger(self.root / "primary.sqlite3")
        self.aux = {name: Ledger(self.root / name, epoch="e" * 32, members=["gway-001"])
                    for name in self.names}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.units = self.root / "units"
        self.units.mkdir()
        for name in stage.UNIT_MODULES:
            path = self.units / name
            path.write_text("[Service]\n")
            path.chmod(0o644)
        for revision in (self.previous, self.target):
            release = self.root / "releases" / revision
            (release / "gway_remote").mkdir(parents=True)
            member = "gway_remote/watchtower_exec_update_gate.py"
            (release / member).write_bytes(b"# fixture")
            (release / "manifest.json").write_bytes(manifest_bytes(revision, {member: b"# fixture"}))
        (self.root / "current").symlink_to("releases/" + self.previous)
        self.reopen()
        for aux in self.aux.values():
            aux.initialize(["d" * 64])
        self.primary.reserve(request_id=self.request, node="gway-001", command="true",
                             principal="fixture", host_key_sha256="a" * 64,
                             expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
        self.assertTrue(self.primary.claim_dispatch(self.request))
        self.primary.mark_dispatched(self.request, confirmed=True)
        self.primary.record_result_state(self.request, "succeeded")
        self.receipt = self.primary.get(self.request)
        for replacement in (patch.object(stage, "verify_processes"),
                            patch.object(stage, "verify_watchtower_http"),
                            patch.object(stage, "run_gate_helper", self.helper)):
            replacement.start()
            self.addCleanup(replacement.stop)

    def helper(self, prefix, record, revision, operation, extra):
        self.assertEqual((prefix, revision, extra), (self.root, self.target, []))
        self.assertEqual(record["token"], self.token)
        try:
            report = transition_all(self.primary, self.aux, operation, record["token"])
        except ValueError as exc:
            return subprocess.CompletedProcess([], 78, json.dumps(failure_report(exc)))
        return subprocess.CompletedProcess([], 0, json.dumps(report))

    def begin(self):
        stage.transition(self.root, "begin", self.target, self.token, previous=self.previous,
                         supervised=True, maintenance_transition=True, unit_root=self.units)

    def interrupt(self, operation, index):
        if index < 2:
            obj, method = self.aux[self.names[index]], "transition_gate"
        else:
            obj = self.primary
            method = "freeze_for_legacy_transition" if operation == "freeze" else "thaw_admission"
        original = getattr(obj, method)

        def after_commit(*args, **kwargs):
            result = original(*args, **kwargs)
            if index == 2 or args[0] == operation:
                raise Interrupted
            return result

        with patch.object(obj, method, after_commit), self.assertRaises(Interrupted):
            if operation == "freeze":
                self.begin()
            else:
                stage.reconcile_watchtower(self.root, self.units)
        self.reopen()
        self.assertEqual(stage.read_journal(self.root)["phase"], "prepared")
        self.assertEqual(self.flags(), [i <= index if operation == "freeze" else i > index
                                        for i in range(3)])

    def flags(self):
        return [aux.transition_gate("owner", self.token)["frozen"] for aux in self.aux.values()] + [
            self.primary.transition_owner_status(self.token)["frozen"]]

    def history(self):
        rows = []
        for aux in self.aux.values():
            with aux.transaction() as db:
                rows.append(list(map(tuple, db.execute("SELECT * FROM reservations ORDER BY identity"))))
        return rows

    def recover(self):
        journal = (self.root / stage.JOURNAL).read_bytes()
        history = self.history()
        self.assertTrue(stage.reconcile_watchtower(self.root, self.units))
        self.reopen()
        self.assertFalse(stage.reconcile_watchtower(self.root, self.units))
        self.assertEqual(self.flags(), [False] * 3)
        self.assertEqual(stage.current_revision(self.root), self.previous)
        self.assertEqual(self.history(), history)
        self.assertEqual(self.primary.get(self.request), self.receipt)
        self.assertFalse(self.primary.claim_dispatch(self.request))
        archived, = (self.root / ".runtime-preparation-receipts").glob("*.json")
        self.assertEqual(archived.read_bytes(), journal)

    def test_first_auxiliary_preserves_later_retained_claim(self):
        self.interrupt("freeze", 0)
        row = dict(repo="1" * 64, identity="2" * 64, token="3" * 32, state="pending")
        other = self.aux[self.names[1]]
        self.assertEqual(other.resolve("gway-001", row)["state"], "reserved")
        self.recover()
        self.assertEqual(self.aux[self.names[1]].counts()["reserved"], 1)

    def test_retained_claim_blocks_preflight_before_journal_or_freeze(self):
        row = dict(repo="1" * 64, identity="2" * 64, token="3" * 32, state="pending")
        self.aux[self.names[1]].resolve("gway-001", row)
        before = self.history()
        with self.assertRaisesRegex(RuntimeError, "auxiliary preflight blocked: coordination_canary"):
            self.begin()
        self.reopen()
        self.assertIsNone(stage.read_journal(self.root))
        self.assertEqual(self.history(), before)
        self.assertEqual(self.flags(), [False] * 3)
        self.assertEqual(self.primary.get(self.request), self.receipt)

    def test_reservation_racing_second_freeze_is_preserved_during_compensation(self):
        first, second = self.aux.values()
        original = first.transition_gate
        row = dict(repo="1" * 64, identity="2" * 64, token="3" * 32, state="pending")
        history = []

        def acquire_then_reserve(operation, token):
            result = original(operation, token)
            if operation == "freeze":
                self.assertEqual(second.resolve("gway-001", row)["state"], "reserved")
                history.extend(self.history())
            return result

        with patch.object(first, "transition_gate", acquire_then_reserve):
            with self.assertRaisesRegex(stage.GateCallError, "auxiliary_freeze_failed recovered"):
                self.begin()
        self.reopen()
        self.assertFalse(stage.reconcile_watchtower(self.root, self.units))
        self.assertEqual(self.flags(), [False] * 3)
        self.assertEqual(self.history(), history)
        self.assertEqual(self.primary.get(self.request), self.receipt)
        self.assertEqual(stage.current_revision(self.root), self.previous)

    def test_both_auxiliaries(self):
        self.interrupt("freeze", 1)
        self.recover()

    def test_primary_commit(self):
        self.interrupt("freeze", 2)
        self.recover()

    def test_first_auxiliary_thaw(self):
        self.interrupt("freeze", 2)
        self.interrupt("thaw", 0)
        self.recover()

    def test_second_auxiliary_thaw(self):
        self.interrupt("freeze", 2)
        self.interrupt("thaw", 1)
        self.recover()

    def test_primary_thaw(self):
        self.interrupt("freeze", 2)
        self.interrupt("thaw", 2)
        self.recover()

    def test_foreign_owner_blocks_recovery_without_partial_thaw(self):
        self.interrupt("freeze", 0)
        other = "f" * 32
        self.aux[self.names[1]].transition_gate("freeze", other)
        before = (self.root / stage.JOURNAL).read_bytes()
        with self.assertRaisesRegex(stage.GateCallError, "watchtower_gate owner helper_error"):
            stage.reconcile_watchtower(self.root, self.units)
        self.reopen()
        self.assertEqual((self.root / stage.JOURNAL).read_bytes(), before)
        self.assertTrue(self.aux[self.names[0]].transition_gate("owner", self.token)["frozen"])
        self.assertTrue(self.aux[self.names[1]].transition_gate("owner", other)["frozen"])
        self.assertEqual(self.primary.get(self.request), self.receipt)
