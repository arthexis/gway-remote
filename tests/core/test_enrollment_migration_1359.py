"""Exercise the explicit maintenance runner on disposable legacy ledgers."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gway_remote import enrollment_id_migration as migration
from gway_remote.watchtower_enrollment_ledger import EnrollmentFailure, Ledger
from tests.support.ledger_migration_1359 import assert_migrated, legacy_fixture, projection


class MigrationTests(unittest.TestCase):
    def source(self, policy):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        path = root / "source.sqlite"
        copies = root / "copies"
        copies.mkdir()
        with closing(sqlite3.connect(path)) as db:
            legacy_fixture(db, policy=policy)
        return path, copies

    def snapshot(self, path):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return projection(db), db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()

    def test_migrate_restore_and_retry(self):
        for policy in (False, True):
            with self.subTest(policy=policy):
                path, copies = self.source(policy)
                before = self.snapshot(path)
                options = dict(network="192.0.2.0/24", gateway="192.0.2.1")
                with self.assertRaises(EnrollmentFailure):
                    Ledger(path, **options)
                self.assertEqual(self.snapshot(path), before)
                self.assertEqual(migration.migrate(path, copies), "migrated")
                saved, = copies.iterdir()
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.snapshot(saved), before)
                with closing(sqlite3.connect(path)) as db:
                    ids = assert_migrated(self, db, before[0])
                ledger = Ledger(path, **options)
                rows = {row["device"]: row for row in ledger.registration_status()}
                self.assertEqual(rows["gway-902"]["execution_hold"], policy)
                self.assertEqual(rows["gway-909"]["host_attestation"], "active")
                self.assertEqual(rows["gway-905"]["enrollment"], "revoked")
                migrated = self.snapshot(path)
                self.assertEqual(migration.migrate(path, copies), "already_current")
                self.assertEqual(list(copies.iterdir()), [saved])
                self.assertEqual(self.snapshot(path), migrated)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(assert_migrated(self, db, before[0]), ids)
                restored = path.with_name("restored.sqlite")
                with closing(sqlite3.connect(saved)) as src, closing(sqlite3.connect(restored)) as dst:
                    src.backup(dst)
                self.assertEqual(self.snapshot(restored), before)

    def test_interrupted_rebuild_rolls_back(self):
        for policy in (False, True):
            with self.subTest(policy=policy):
                path, copies = self.source(policy)
                before = self.snapshot(path)
                statements = migration._statements

                def interrupted(sql):
                    for statement in statements(sql):
                        yield statement
                        if "DROP TABLE devices;" in statement:
                            raise RuntimeError("synthetic interruption")

                with patch.object(migration, "_statements", interrupted):
                    with self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
                        migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)
                saved, = copies.iterdir()
                self.assertEqual(self.snapshot(saved), before)
                self.assertEqual(migration.migrate(path, copies), "migrated")

    def test_pending_work_defers_maintenance(self):
        for state in ("pending", "reserved", "config_written", "runtime_applied"):
            with self.subTest(state=state):
                path, copies = self.source(True)
                with closing(sqlite3.connect(path)) as db:
                    if state == "pending":
                        db.execute("UPDATE provisioning_resets SET state='pending',completed_at=NULL")
                    else:
                        db.execute("UPDATE operations SET state=? WHERE id='2'", (state,))
                    db.commit()
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "pending lifecycle"):
                    migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)

    def test_unexpected_source_schema_is_preserved(self):
        for column in ("id", "legacy_note"):
            with self.subTest(column=column):
                path, copies = self.source(False)
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"ALTER TABLE devices ADD COLUMN {column} TEXT DEFAULT 'keep'")
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "unexpected enrollment schema"):
                    migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)
