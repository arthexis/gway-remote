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
        self.assertEqual(list_declarations(self.db)[0]["tools"][0]["declared_scope"], "execute")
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


    def test_cli_uses_explicit_catalog_for_three_operations_without_runtime_changes(self):
        import argparse
        import contextlib
        import io
        import json
        from unittest.mock import patch
        from gway_remote.cli import provider

        raw_path = self.path.with_name("manifest.json")
        raw_path.write_bytes(manifest())
        parser = argparse.ArgumentParser()
        provider.register(parser.add_subparsers(dest="command"), [])

        def run(*arguments):
            output = io.StringIO()
            args = parser.parse_args(["provider", *arguments, "--declaration-db", str(self.path), "-j"])
            with contextlib.redirect_stdout(output):
                self.assertTrue(provider.dispatch(args, parser))
            return json.loads(output.getvalue())

        # The default installed registry is not read or changed by fixture operations.
        with patch("gway_remote.provider_local_registration.register_local", side_effect=AssertionError("runtime registration")), \
             patch("gway_remote.provider_local_registration.unregister_local", side_effect=AssertionError("runtime withdrawal")), \
             patch("gway_remote.provider_local_registration.list_registered", side_effect=AssertionError("runtime listing")):
            result = run("register", str(raw_path))
            self.assertTrue(result["declaration_changed"])
            self.assertFalse(result["runtime_registered"])
            self.assertFalse(run("register", str(raw_path))["declaration_changed"])
            before = self.path.read_bytes()
            listed = run("list")
            self.assertFalse(listed["runtime_catalog"])
            self.assertEqual(listed["declarations"][0]["tools"][0]["tool_name"], "status")
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(run("unregister", "fixture", "--if-event", str(result["event_sequence"]+1))["status"], "stale")
            self.assertEqual(run("list")["declarations"][0]["event_sequence"], result["event_sequence"])
            self.assertTrue(run("unregister", "fixture", "--if-event", str(result["event_sequence"]))["declaration_changed"])
            self.assertEqual(run("list")["declarations"], [])
            self.assertFalse(run("unregister", "fixture")["declaration_changed"])

    def test_cli_catalog_rejects_unknown_schema(self):
        from gway_remote.provider_declaration_store import open_declaration_fixture
        wrong = self.path.with_name("unrelated.sqlite")
        with sqlite3.connect(wrong) as db:
            db.execute("CREATE TABLE unrelated (value TEXT)")
        before = wrong.read_bytes()
        with self.assertRaises(ValueError):
            with open_declaration_fixture(wrong, read_only=False):
                self.fail("unknown schema accepted")
        self.assertEqual(before, wrong.read_bytes())


    def test_empty_provider_is_present_in_list(self):
        import json
        raw = json.loads(manifest())
        raw["tools"] = []
        register_declaration(self.db, json.dumps(raw).encode())
        listed = list_declarations(self.db)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["source_id"], "fixture")
        self.assertEqual(listed[0]["tools"], [])

    def test_stale_automatic_cleanup_cannot_withdraw_latest_event(self):
        a = register_declaration(self.db, manifest())
        b = register_declaration(self.db, manifest(revision="b" * 40))
        result = unregister_declaration(self.db, "fixture", expected_event=a["event_sequence"])
        self.assertEqual(result["status"], "stale")
        self.assertFalse(result["declaration_changed"])
        self.assertEqual(list_declarations(self.db)[0]["event_sequence"], b["event_sequence"])
        self.assertEqual(self.count("provider_events"), 2)
        self.assertTrue(unregister_declaration(self.db, "fixture", expected_event=b["event_sequence"])["declaration_changed"])
        c = register_declaration(self.db, manifest(revision="b" * 40))
        self.assertEqual(unregister_declaration(self.db, "fixture", expected_event=b["event_sequence"])["status"], "stale")
        self.assertEqual(list_declarations(self.db)[0]["event_sequence"], c["event_sequence"])

    def test_same_revision_updates_retain_historical_tool_snapshots(self):
        import json
        register_declaration(self.db, manifest())
        register_declaration(self.db, manifest(read=False))
        rows = self.db.execute("SELECT tool_snapshot FROM provider_events ORDER BY event_sequence").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(json.loads(rows[0][0])[0]["annotations"]["readOnlyHint"])
        self.assertFalse(json.loads(rows[1][0])[0]["annotations"]["readOnlyHint"])
        self.assertEqual(self.count("provider_revisions"), 1)
        self.assertEqual(self.count("provider_tools"), 1)
        self.assertEqual(list_declarations(self.db)[0]["tools"][0]["declared_scope"], "execute")


    def test_coverage_comparison_does_not_infer_runtime_authority(self):
        import argparse
        import contextlib
        import io
        import json
        from unittest.mock import patch
        from gway_remote.cli import provider

        register_declaration(self.db, manifest())
        register_declaration(self.db, manifest("missing_binding"))
        register_declaration(self.db, manifest("different", revision="b"*40))
        register_declaration(self.db, manifest("disabled"))
        installed = [
            dict(source_id="fixture", revision="a"*40, registered=True, enabled=True),
            dict(source_id="different", revision="a"*40, registered=True, enabled=True),
            dict(source_id="disabled", revision="a"*40, registered=True, enabled=False),
            dict(source_id="old_only", revision="a"*40, registered=True, enabled=True),
        ]
        before = self.path.read_bytes()
        parser = argparse.ArgumentParser()
        provider.register(parser.add_subparsers(dest="command"), [])
        args = parser.parse_args(["provider", "list", "--declaration-db", str(self.path),
                                  "--compare-installed", "-j"])
        output = io.StringIO()
        with patch("gway_remote.provider_local_registration.list_registered",
                   return_value={"providers": installed}), contextlib.redirect_stdout(output):
            self.assertTrue(provider.dispatch(args, parser))
        result = json.loads(output.getvalue())
        self.assertFalse(result["runtime_catalog"])
        coverage = result["coverage"]
        self.assertFalse(coverage["authority_changed"])
        self.assertEqual(coverage["runtime_catalog_verification"], "not_checked")
        self.assertEqual(coverage["same_revision_count"], 1)
        self.assertEqual({p["source_id"]: p["status"] for p in coverage["providers"]},
                         {"fixture": "same_declared_revision", "missing_binding": "declaration_only",
                          "different": "revision_mismatch", "disabled": "installed_disabled",
                          "old_only": "installed_only"})
        self.assertEqual(self.path.read_bytes(), before)
