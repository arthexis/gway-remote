"""Exercise real SQLite metadata transitions in isolated, non-runtime databases."""
import sqlite3
import tempfile
from pathlib import Path
import unittest

from gway_remote.provider_declaration_store import (
    initialize_fixture, list_declarations, register_declaration, unregister_declaration,
)
from tests.core.test_provider_declaration_lifecycle import manifest


class DeclarationStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fixture.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        initialize_fixture(self.db)

    def count(self, table):
        return self.db.execute("SELECT count(*) FROM " + table).fetchone()[0]

    def test_register_repeat_and_revision_update(self):
        raw = manifest()
        self.assertTrue(register_declaration(self.db, raw)["declaration_changed"])
        before = self.db.total_changes
        self.assertFalse(register_declaration(self.db, raw)["declaration_changed"])
        self.assertEqual(before, self.db.total_changes)
        self.assertTrue(register_declaration(self.db, manifest(read=False))["declaration_changed"])
        self.assertEqual(self.count("providers"), 1)
        self.assertEqual(self.count("provider_revisions"), 1)
        self.assertEqual(self.count("provider_events"), 2)
        self.assertEqual(list_declarations(self.db)[0]["declared_scope"], "execute")
        self.assertFalse(list_declarations(self.db)[0]["runtime_registered"])

    def test_history_withdrawal_and_reactivation(self):
        a = manifest()
        b = manifest(revision="b" * 40)
        register_declaration(self.db, a)
        register_declaration(self.db, b)
        register_declaration(self.db, manifest("another_fixture"))
        self.assertEqual(self.count("provider_revisions"), 3)
        self.assertTrue(unregister_declaration(self.db, "fixture")["declaration_changed"])
        self.assertEqual([i["source_id"] for i in list_declarations(self.db)], ["another_fixture"])
        self.assertFalse(unregister_declaration(self.db, "fixture")["declaration_changed"])
        self.assertFalse(unregister_declaration(self.db, "never_registered")["declaration_changed"])
        self.assertEqual(self.count("provider_revisions"), 3)
        self.assertEqual(self.count("provider_tools"), 3)
        register_declaration(self.db, a)
        self.assertEqual(self.count("provider_revisions"), 3)
        self.assertEqual(list_declarations(self.db)[1]["revision"], "a" * 40)
        history = self.db.execute("SELECT action FROM provider_events WHERE provider_id=1 ORDER BY event_sequence").fetchall()
        self.assertEqual(history, [("alta",), ("alta",), ("baja",), ("alta",)])

    def test_list_has_no_writes_or_artifact_details(self):
        register_declaration(self.db, manifest())
        before = self.path.read_bytes()
        rows = list_declarations(self.db)
        self.assertNotIn("/inert/fixture", repr(rows))
        self.assertEqual(before, self.path.read_bytes())

    def test_event_failure_rolls_back_all_rows(self):
        self.db.execute("CREATE TRIGGER fixture_fail BEFORE INSERT ON provider_events BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            register_declaration(self.db, manifest())
        for table in ("providers", "provider_revisions", "provider_tools", "provider_events"):
            self.assertEqual(self.count(table), 0)

    def test_initialize_rejects_existing_database(self):
        with self.assertRaises(ValueError):
            initialize_fixture(self.db)
