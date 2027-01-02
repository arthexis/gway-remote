"""Product-neutral declarations exercise existing registrations, never providers."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.cli import provider
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.provider_registration_contract import reconcile_registered


class RegistrationContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.artifact = self.root / "sample-provider"
        self.artifact.write_bytes(b"inert fixture that cannot be launched")
        self.artifact.chmod(0o755)
        self.entry = SourceRegistration(
            "fixture", "a" * 40, str(self.artifact), (str(self.artifact), "--fixture"),
            "arthe", True)
        self.declaration = {
            "schema_version": 1, "source_id": "fixture", "revision": "a" * 40,
            "transport": {"type": "stdio", "executable": str(self.artifact),
                          "argv": list(self.entry.argv),
                          "executable_sha256": hashlib.sha256(self.artifact.read_bytes()).hexdigest()},
            "tools": [
                {"name": "status", "description": "Read fixture state", "inputSchema": {"type": "object"},
                 "annotations": {"readOnlyHint": True}},
                {"name": "set_display", "description": "Set fixture display",
                 "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}},
            ],
        }
        mock = patch("gway_remote.provider_registration_evidence.discover_installed_providers",
                     return_value=(self.entry,))
        self.discover = mock.start()
        self.addCleanup(mock.stop)
        mock = patch("gway_remote.provider_registration_contract.os.geteuid", return_value=0)
        mock.start()
        self.addCleanup(mock.stop)

    def raw(self):
        return json.dumps(self.declaration).encode()

    def test_declared_read_and_execute_reconcile_without_changing_authority(self):
        before = self.artifact.stat()
        normal = reconcile_registered(self.raw())
        preview = reconcile_registered(self.raw(), no_mutate=True)
        self.assertEqual(normal, preview)
        self.assertEqual(normal["read_count"], 1)
        self.assertEqual(normal["execute_count"], 1)
        self.assertTrue(normal["registered"])
        self.assertFalse(normal["changed"])
        self.assertFalse(normal["authority_changed"])
        self.assertEqual(normal["runtime_catalog_verification"], "not_checked")
        self.assertNotIn(str(self.root), json.dumps(normal))
        self.assertEqual(self.artifact.stat().st_mtime_ns, before.st_mtime_ns)

    def test_unregistered_or_conflicting_sources_never_create_authority(self):
        self.discover.return_value = ()
        with self.assertRaises(ValueError):
            reconcile_registered(self.raw())
        self.discover.return_value = (self.entry,)
        self.declaration["transport"]["argv"].append("--different")
        with self.assertRaises(ValueError):
            reconcile_registered(self.raw())
        self.assertEqual(list(self.root.iterdir()), [self.artifact])

    def test_cli_uses_generic_path_for_existing_execute_declaration(self):
        manifest = self.root / "declaration.json"
        manifest.write_bytes(self.raw())
        parser = argparse.ArgumentParser()
        provider.register(parser.add_subparsers(dest="command"), [])
        args = parser.parse_args(["provider", "register", str(manifest), "-j", "-M", "-t"])
        output, timing = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(timing):
            self.assertTrue(provider.dispatch(args, parser))
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "already_registered")
        self.assertFalse(result["authority_changed"])
        self.assertIn("provider register:", timing.getvalue())
