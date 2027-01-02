"""Read-only SQLite projection of already registered node tools."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.mcp_node_providers import dispatch_node_provider_request
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.provider_declaration_store import (
    initialize_fixture, register_declaration, unregister_declaration,
)
from tests.core.test_provider_declaration_lifecycle import manifest


READ = {"name": "status", "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True}}
OTHER = {"name": "other", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": False}}


def installed(source):
    return SourceRegistration(source_id=source, revision="a" * 40,
                              executable="/inert/fixture", argv=("/inert/fixture",),
                              run_as="fixture", enabled=True)


class CatalogProjectionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "declarations.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        initialize_fixture(self.db)

    def catalog(self, *, configured=True):
        env = {"GWAY_PROVIDER_DECLARATION_DB": str(self.path)} if configured else {
            "GWAY_PROVIDER_DECLARATION_DB": ""}
        with (patch.dict(os.environ, env),
              patch("gway_remote.mcp_node_providers._catalog",
                    return_value={"read": [READ], "execute_required": [OTHER]}),
              patch("gway_remote.mcp_node_providers.call_source_tool") as call):
            reply = dispatch_node_provider_request(
                [installed("fixture"), installed("legacy")],
                {"operation": "provider_list"}, node_id="gway-test",
                trusted_scope="read")
            call.assert_not_called()
        return {row["provider"]: row["tools"] for row in reply["providers"]}

    def test_current_declaration_restricts_only_existing_tools(self):
        register_declaration(self.db, manifest())
        register_declaration(self.db, manifest("not_installed"))
        before = self.path.read_bytes()
        self.assertEqual(self.catalog(), {"fixture": [READ], "legacy": [READ, OTHER]})
        self.assertEqual(self.path.read_bytes(), before)

    def test_scope_disagreement_and_revision_disagreement_hide_tools(self):
        register_declaration(self.db, manifest(read=False))
        self.assertEqual(self.catalog()["fixture"], [])
        register_declaration(self.db, manifest(revision="b" * 40))
        self.assertEqual(self.catalog()["fixture"], [])

    def test_withdrawal_and_reactivation(self):
        register_declaration(self.db, manifest())
        unregister_declaration(self.db, "fixture")
        self.assertEqual(self.catalog()["fixture"], [])
        register_declaration(self.db, manifest())
        self.assertEqual(self.catalog()["fixture"], [READ])

    def test_disabled_reader_leaves_legacy_catalog_intact(self):
        register_declaration(self.db, manifest())
        self.assertEqual(self.catalog(configured=False)["fixture"], [READ, OTHER])

    def test_invalid_database_cannot_add_tools(self):
        self.path = self.path.with_name("missing.sqlite")
        self.assertEqual(self.catalog(), {"fixture": [], "legacy": []})


if __name__ == "__main__":
    unittest.main()
