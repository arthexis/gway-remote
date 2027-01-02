"""Synthetic coverage for shared gateway admissions and durable cutover."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gway_remote import periodic_execution_health as periodic
from gway_remote.mcp_health_probe_contract import NODE as PROBE_NODE, nonce_command
from gway_remote.mcp_health_probe_execution import ProbeExecution
from gway_remote.periodic_health_contract import RETENTION, current_slot, request_id
from gway_remote.watchtower_exec_transport import RequestLedger, TransitionOwnershipMismatch

TIMER_NODE = "gway-880007"
ORDINARY_NODE = "gway-880008"
PRINCIPAL = "a" * 24
PIN = "b" * 64
TOKEN = "c" * 32


class GatewayOwnershipTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "requests.sqlite3"
        self.ledger = RequestLedger(self.path, timer_nodes=(TIMER_NODE, ORDINARY_NODE))
        self.slot = current_slot()

    def reserve(self, rid):
        self.ledger.reserve(
            request_id=rid, node=ORDINARY_NODE, command="true", principal=PRINCIPAL,
            host_key_sha256=PIN,
            expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        )

    def probe(self, rid):
        execution = Mock(ledger=self.ledger)
        execution.relay.transport.invoke.return_value = {
            "node": PROBE_NODE, "request_id": rid, "status": "accepted",
        }
        probe = ProbeExecution(execution)
        args = {"node": PROBE_NODE, "request_id": rid, "command": nonce_command(rid),
                "wait_seconds": 0}
        with patch.object(probe, "_check", return_value=PIN):
            status = probe.start(PRINCIPAL, args)["status"]
        return status, execution.relay.transport.invoke.call_count

    def test_fence_blocks_all_claims_and_purge_after_reopen(self):
        ordinary = "d" * 32
        existing_probe = "e" * 32
        self.reserve(ordinary)
        self.assertEqual(self.probe(existing_probe), ("dispatched", 1))
        self.assertTrue(periodic.claim(self.ledger, TIMER_NODE, self.slot, PIN))
        self.ledger.freeze_for_gateway_cutover(TOKEN)

        self.ledger = RequestLedger(self.path)
        self.ledger.freeze_for_gateway_cutover(TOKEN)
        with self.assertRaises(TransitionOwnershipMismatch):
            self.ledger.freeze_for_gateway_cutover("f" * 32)
        with self.assertRaisesRegex(TransitionOwnershipMismatch, "verified gateway cutover"):
            self.ledger.thaw_admission(TOKEN)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "gateway admission closed"):
            self.reserve("1" * 32)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "gateway health admission closed"):
            self.probe("2" * 32)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "periodic admission closed"):
            periodic.claim(self.ledger, TIMER_NODE, self.slot + RETENTION + 1, PIN)
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT slot FROM periodic_health_clock").fetchone()[0],
                             self.slot)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "gateway health admission closed"):
                db.execute("DELETE FROM periodic_health_receipts")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "verified gateway cutover"):
                db.execute("DELETE FROM request_admission_gate")
        self.assertEqual(self.probe(existing_probe), ("dispatched", 0))
        periodic.record(self.ledger, TIMER_NODE, self.slot, PIN, "succeeded")
        with self.ledger.read_connection() as db:
            self.assertEqual(db.execute("SELECT state FROM periodic_health_receipts").fetchone()[0],
                             "succeeded")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM gateway_request_id_ownership")
                             .fetchone()[0], 3)

    def test_unclaimed_periodic_id_is_reserved_globally_from_first_admission(self):
        rid = request_id(TIMER_NODE, self.slot)
        with self.assertRaisesRegex(PermissionError, "reserved for periodic"):
            self.reserve(rid)
        self.ledger = RequestLedger(self.path)
        with self.assertRaisesRegex(PermissionError, "request_id_conflict"):
            self.probe(rid)
        with self.assertRaisesRegex(PermissionError, "outside sealed inventory"):
            periodic.claim(self.ledger, "gway-880009", self.slot, PIN)
        self.assertTrue(periodic.claim(self.ledger, TIMER_NODE, self.slot, PIN))
        changed = RequestLedger(self.path, timer_nodes=(TIMER_NODE,))
        with self.assertRaisesRegex(RuntimeError, "inventory changed"):
            with changed.connection():
                self.fail("different inventory admitted")

    def test_pruned_periodic_id_stays_owned_across_nodes_and_restart(self):
        rid = request_id(TIMER_NODE, self.slot)
        self.assertTrue(periodic.claim(self.ledger, TIMER_NODE, self.slot, PIN))
        periodic.record(self.ledger, TIMER_NODE, self.slot, PIN, "succeeded")
        self.assertTrue(periodic.claim(self.ledger, TIMER_NODE, self.slot + RETENTION + 1, PIN))
        self.ledger = RequestLedger(self.path)
        with self.ledger.read_connection() as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM periodic_health_receipts WHERE request_id=?", (rid,)).fetchone())
            self.assertEqual(db.execute(
                "SELECT retired FROM gateway_request_id_ownership WHERE request_id=?", (rid,)
            ).fetchone()[0], 1)
        with self.assertRaisesRegex(PermissionError, "reserved for periodic"):
            self.reserve(rid)
        with self.assertRaisesRegex(PermissionError, "request_id_conflict"):
            self.probe(rid)
        self.assertFalse(periodic.claim(self.ledger, TIMER_NODE, self.slot, PIN))
        with self.ledger.connection() as db:
            db.execute("PRAGMA recursive_triggers=OFF")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "already owned"):
                db.execute("INSERT OR REPLACE INTO gateway_request_id_ownership(request_id,kind,node,principal) VALUES (?,?,?,?)",
                           (rid, "ordinary", ORDINARY_NODE, PRINCIPAL))

    def test_migration_registers_history_and_rejects_conflicts_atomically(self):
        from gway_remote.gateway_request_ownership import ensure_probe_table

        self.ledger = RequestLedger(self.path)
        with patch("gway_remote.watchtower_exec_transport.migrate_request_ownership",
                   side_effect=ensure_probe_table):
            with self.ledger.connection() as db:
                db.execute("UPDATE gway_exec_schema_stamp SET revision=6")
                db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?)",
                           ("d" * 32, ORDINARY_NODE, PRINCIPAL, PIN, PIN, "true",
                            "expiry", "dispatching", "created", "updated"))
                db.execute("INSERT INTO health_probe_requests VALUES (?,?,?,?,?,?,?)",
                           ("d" * 32, PRINCIPAL, PIN, 0, "uncertain", 0, None))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "already owned"):
            with self.ledger.connection():
                self.fail("conflicting history was accepted")
        with self.ledger.read_connection() as db:
            self.assertEqual(db.execute("SELECT revision FROM gway_exec_schema_stamp").fetchone()[0],
                             6)
            self.assertIsNone(db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='gateway_request_id_ownership'").fetchone())
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE health_probe_requests SET request_id=?", ("e" * 32,))
        with self.ledger.connection() as db:
            owners = db.execute("SELECT kind FROM gateway_request_id_ownership ORDER BY request_id")
            self.assertEqual([row[0] for row in owners], ["ordinary", "probe"])
            self.assertEqual(db.execute("SELECT state FROM requests").fetchone()[0], "dispatching")
