"""Watchtower compatibility contracts for #1359, using disposable SQLite only."""
import base64
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from tests.support.ledger_rows import hold_row
from gway_remote import managed_satellite as satellite
from gway_remote import node_registry_inventory as inventory
from gway_remote import watchtower_exec_eligibility as eligibility
from gway_remote.node_reachability import observe
from gway_remote.watchtower_adopt import adopt
from gway_remote.watchtower_attest import attest_in_transaction
from gway_remote.watchtower_enrollment_ledger import Ledger, EnrollmentRejected


def encoded(data):
    return base64.b64encode(data).decode("ascii")


A, B, MISSING = "gway-901", "gway-902", "gway-903"
KEY, OTHER = encoded(b"a" * 32), encoded(b"b" * 32)
HOST = "ssh-ed25519 " + encoded(bytes([0, 0, 0, 11]) + b"ssh-ed25519" + bytes([0, 0, 0, 32]) + b"h" * 32)
POOL = dict(network="192.0.2.0/24", gateway="192.0.2.1")


class LedgerCompatibility(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "synthetic.sqlite"
        self.ledger = Ledger(self.path, **POOL)
        self.peer(B, OTHER, 3)
        self.peer(A, KEY, 2)
        with self.ledger._connect() as db:
            self.assertEqual(attest_in_transaction(db, A, HOST), "attested")

    def peer(self, name, key, number):
        config = self.root / "fixture.conf"
        address = f"192.0.2.{number}/32"
        config.write_text(f"[Peer]\nPublicKey = {key}\nAllowedIPs = {address}\n")
        runner = Mock(return_value=Mock(stdout=f"{key} {address}\n"))
        return adopt(self.ledger, node=name, public_key=key, config=config, runner=runner)

    def test_bindings(self):
        self.assertEqual(self.peer(A, KEY, 2)["state"], "already_adopted")
        with self.assertRaisesRegex(ValueError, "another node"):
            self.peer(B, KEY, 2)
        with self.ledger._connect() as db:
            self.assertEqual(attest_in_transaction(db, A, HOST), "already_attested")
            with self.assertRaisesRegex(ValueError, "another node"):
                attest_in_transaction(db, B, HOST)
        nodes = self.ledger.inspection_snapshot()["nodes"]
        self.assertEqual([n["node"] for n in nodes], [A, B])
        self.assertEqual(nodes[0]["host_identity"]["host_public_key"], HOST)
        self.assertEqual(nodes[0]["wireguard_identity"], KEY)
        self.assertFalse(nodes[1].get("host_identity"))
        self.assertEqual(self.ledger.status()["devices"], 2)
        self.assertEqual(self.ledger.registration_status(MISSING)[0]["enrollment"], "absent")

    def test_optional_policy(self):
        self.assertFalse(self.ledger.registration_status(A)[0]["execution_hold"])
        with self.ledger._connect() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='execution_eligibility'").fetchone())
            db.execute(eligibility.DDL)
            hold_row(db, A, HOST, "2020-01-01", "fixture")
        with patch.object(eligibility.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(PermissionError, "verified active"):
                eligibility.set_eligibility(B, True, ledger=self.path)
        with self.assertRaisesRegex(ValueError, "explicit execution hold"):
            self.ledger.reset_plan(A)
        first, second = self.ledger.registration_status()
        self.assertTrue(first["execution_hold"])
        self.assertFalse(second["execution_hold"])
        self.assertEqual(first["execution_eligibility"], "not eligible")
        with self.ledger._connect() as db:
            self.assertEqual(db.execute("SELECT device,enabled FROM execution_eligibility").fetchall()[0][:], (A, 0))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_inventory(self):
        data = dict(environment="laboratory", roles=["test"], purpose="fixture",
                    location="lab", maintenance_policy="lab-eligible")
        with patch.object(inventory.os, "geteuid", return_value=0):
            inventory.set_metadata(A, data, ledger=self.path)
            with self.assertRaisesRegex(PermissionError, "verified active"):
                inventory.set_metadata(B, data, ledger=self.path)
        first, second = inventory.build(self.path)["nodes"]
        self.assertEqual(first["node"], A)
        self.assertEqual(first["operational_metadata"]["purpose"], "fixture")
        self.assertFalse(second["execute_eligible"])

    def test_reachability(self):
        runner = Mock(return_value=Mock(stdout=f"{KEY} 999\n{OTHER} 1\nunknown 999\n"))
        now = datetime.fromtimestamp(1000, timezone.utc)
        self.assertEqual(observe(self.path, runner=runner, now=now),
                         {A: {"reachable": "reachable", "observed_at": "1970-01-01T00:16:39+00:00"}})

    def test_transport_lookup(self):
        config = self.root / "unused"
        probe = Mock()
        with (patch.object(satellite, "SOURCES", {A}),
              patch.object(self.ledger, "collector_session_identity", return_value=HOST),
              patch.object(satellite.os, "geteuid", return_value=0),
              patch.object(Path, "lstat", return_value=Mock(st_uid=0, st_mode=0o40700)),
              patch.object(satellite.os, "fstat", return_value=Mock(st_uid=0, st_mode=0o100600))):
            with self.assertRaisesRegex(EnrollmentRejected, "unavailable"):
                satellite.prepare_transport(self.ledger, None, A, OTHER, HOST, config=config, probe=probe)
            with (patch.object(Path, "read_bytes", side_effect=OSError("config reached")) as read,
                  self.assertRaisesRegex(OSError, "config reached")):
                satellite.prepare_transport(self.ledger, None, A, KEY, HOST, config=config, probe=probe)
            read.assert_called_once_with()
        probe.assert_not_called()

    def test_reopen_backup_and_history(self):
        with self.ledger._connect() as db:
            db.execute("INSERT INTO provisioning_resets VALUES ('old',?,'completed','{}','2000','2001')", (A,))
            db.execute("INSERT INTO host_identity_rotations VALUES ('past',?,?,?,?,?,'2000','committed')",
                       (A, OTHER, "former", "historical", "synthetic"))
            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at,revoked_at) "
                       "VALUES ('old',?,'inert','2000','1999')", (B,))
            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                       "VALUES ('old','inert','old',?,'2000')", (B,))
            self.assertEqual(self.ledger._allocate(db, []), "192.0.2.4/32")

        def snapshot(ledger):
            tables = ("devices", "host_identities", "operations", "invitations",
                      "bootstrap_sessions", "provisioning_resets", "host_identity_rotations")
            with ledger._connect() as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                rows = {table: sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                        for table in tables}
            return rows, ledger.registration_status()

        original = snapshot(self.ledger)
        backup = self.root / "backup.sqlite"
        with self.ledger._connect() as db, sqlite3.connect(backup) as copy:
            db.backup(copy)
        self.assertEqual(snapshot(Ledger(self.path, **POOL)), original)
        self.assertTrue(self.ledger.revoke_host_identity(A))
        self.assertEqual(self.ledger.registration_status(A)[0]["host_attestation"], "revoked")
        with sqlite3.connect(backup) as copy, self.ledger._connect() as db:
            copy.backup(db)
        self.assertEqual(snapshot(self.ledger), original)

    def test_optional_foreign_keys(self):
        with self.ledger._connect() as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(eligibility.DDL)
            hold_row(db, B, "unbound", "2020-01-01", "fixture")
            for name in (A, B):
                with self.subTest(name=name), self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM devices WHERE device=?", (name,))
            for values in [(A, "distinct", "192.0.2.4/32"),
                           (MISSING, KEY, "192.0.2.4/32"),
                           (MISSING, "distinct", "192.0.2.2/32")]:
                with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO devices(device,public_key,address,state,operation_id) "
                               "VALUES (?,?,?,'active','other')", values)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_reset_journal_and_scoped_cleanup(self):
        _, prior = self.ledger.reset_plan(A)
        self.assertEqual(prior["peer"]["public_key"], KEY)
        self.assertEqual(prior["host"]["host_public_key"], HOST)
        self.assertIsNone(prior["grant"])
        other = self.ledger.reset_plan(B)
        ident = self.ledger.begin_reset(A, prior)
        self.assertEqual(self.ledger.reset_plan(A), (ident, prior))
        self.assertEqual(self.ledger.registration_status(A)[0]["enrollment"], "revoked")
        self.ledger.finish_reset(A, ident)
        self.assertEqual(self.ledger.reset_plan(B), other)
        self.assertEqual(self.ledger.registration_status(A)[0]["enrollment"], "absent")
        with self.ledger._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations WHERE device=?", (A,)).fetchone()[0], 2)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_advance_only_changes_pending_operation(self):
        with self.ledger._connect() as db:
            operation = db.execute("SELECT operation_id FROM devices WHERE device=?", (A,)).fetchone()[0]
            db.execute("UPDATE devices SET state='pending' WHERE device=?", (A,))
            db.execute("UPDATE host_identities SET operation_id=?,state='pending' WHERE device=?", (operation, A))
            db.execute("UPDATE operations SET state='reserved' WHERE id=?", (operation,))
        other = self.ledger.reset_plan(B)
        with sqlite3.connect(self.path) as source, sqlite3.connect(self.root / "rollback.sqlite") as target:
            source.backup(target)
        rollback = Ledger(self.root / "rollback.sqlite", **POOL)
        rollback.advance(operation, "rolled_back")
        status = rollback.registration_status(A)[0]
        self.assertEqual((status["enrollment"], status["host_attestation"]), ("absent", "absent"))
        self.assertEqual(rollback.reset_plan(B), other)
        self.ledger.advance(operation, "committed")
        status = self.ledger.registration_status(A)[0]
        self.assertEqual((status["enrollment"], status["host_attestation"]), ("active", "active"))
        self.assertEqual(self.ledger.reset_plan(B), other)


class LegacyFixture(unittest.TestCase):
    def test_frozen_source_with_and_without_policy(self):
        from tests.support.ledger_migration_1359 import legacy_fixture, projection

        for policy in (False, True):
            with self.subTest(policy=policy), sqlite3.connect(":memory:") as db:
                legacy_fixture(db, policy=policy)
                before = projection(db)
                self.assertNotIn("id", before["devices"][0])
                self.assertEqual("execution_eligibility" in before, policy)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("SELECT count(*) FROM devices").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT count(*) FROM host_identities").fetchone()[0], 2)
                if policy:
                    self.assertEqual(db.execute("SELECT device,enabled FROM execution_eligibility").fetchall(),
                                     [("gway-902", 0)])
