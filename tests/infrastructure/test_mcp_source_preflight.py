"""Offline MCP pilot checks. Never invoke a real provider."""
from dataclasses import replace
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote.mcp_source_registry import SourceRegistration

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/mcp-source-preflight.py"
spec = importlib.util.spec_from_file_location("mcp_source_preflight", SCRIPT)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        revision = "a" * 40
        self.pinned = root / "releases" / revision / "bin" / "source"
        self.current = root / "current" / "bin" / "source"
        for path in (self.pinned, self.current):
            path.parent.mkdir(parents=True)
            path.touch(mode=0o700)
        self.source = SourceRegistration("pilot", revision, str(self.pinned),
                                         (str(self.pinned),), "pilot", enabled=True)
        self.read = {"name": "approved", "inputSchema": {"type": "object"},
                     "annotations": {"readOnlyHint": True}}
        self.uid = self.enterContext(patch.object(preflight.os, "geteuid", return_value=1000))
        self.user = self.enterContext(patch.object(preflight.pwd, "getpwuid",
                                                   return_value=SimpleNamespace(pw_name="pilot")))
        self.discover = self.enterContext(patch.object(preflight, "list_source_tools"))

    def test_rejects_mutable_and_unapproved_executable(self):
        current = str(self.current)
        with self.assertRaisesRegex(ValueError, "pinned release"):
            preflight.verify_source(replace(self.source, executable=current, argv=(current,)), [self.read])
        self.discover.assert_not_called()

    def test_requires_matching_non_root_identity(self):
        for uid, user in ((0, "pilot"), (1000, "other")):
            self.uid.return_value = uid
            self.user.return_value = SimpleNamespace(pw_name=user)
            with self.subTest(uid=uid, user=user), self.assertRaisesRegex(ValueError, "identity"):
                preflight.verify_source(self.source, [self.read])
        self.discover.assert_not_called()

    def test_requires_read_only_approval_before_discovery(self):
        for catalog in ([], [{**self.read, "annotations": {}}],
                        [{**self.read, "annotations": {"readOnlyHint": False}}],
                        [{**self.read, "annotations": {"readOnlyHint": True, "destructiveHint": True}}]):
            with self.subTest(catalog=catalog), self.assertRaisesRegex(ValueError, "read-only catalog"):
                preflight.verify_source(self.source, catalog)
        self.discover.assert_not_called()

    def test_catalog_mismatch_fails_closed(self):
        for tool in ({"name": "unexpected"}, {**self.read, "annotations": {"readOnlyHint": 1}}):
            self.discover.return_value = [tool]
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, "catalog differs"):
                preflight.verify_source(self.source, [self.read])

    def test_exact_approved_catalog(self):
        self.discover.return_value = [self.read]
        self.assertEqual(preflight.verify_source(self.source, [self.read]), ["approved"])
        self.discover.assert_called_once_with(self.source, timeout=10)
