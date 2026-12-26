"""Disposable installed and gateway declaration tests. No command launch."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gway_remote import maintenance_provider_facts as facts
from gway_remote.mcp_source_registry import SourceRegistration


class ActiveLinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        ctx = patch.object(Path, "home", return_value=home)
        ctx.start()
        self.addCleanup(ctx.stop)
        root = home / ".local/share/gway-agent-ops"
        self.revision = "a" * 40
        self.target = root / "releases" / self.revision
        self.link = root / "current"
        (self.target / "bin").mkdir(parents=True)
        self.exe = self.target / "bin/agent-mcp"
        self.exe.write_bytes(b"synthetic")
        self.exe.chmod(0o700)
        self.link.symlink_to(self.target)
        self.pin = facts.Pin("b" * 64, None, (), facts._stamp(self.link.lstat()))
        path = str(self.link / "bin/agent-mcp")
        self.row = SourceRegistration("agentops", self.revision, path, (path,), "arthe", True)

    def test_active_release_is_only_measured_at_reviewed_target(self):
        with patch.object(facts, "_file", wraps=facts._file) as measure:
            self.assertEqual(
                facts._launcher(self.row, {"agentops": self.pin}), facts._file(self.exe)
            )
            self.assertEqual(measure.call_args_list[0].args, (self.exe,))
        with self.assertRaises(PermissionError):
            facts._launcher(self.row, None)

    def test_replaced_link_even_to_identical_target(self):
        self.link.rename(self.link.with_name("old"))
        self.link.symlink_to(self.target)
        with self.assertRaises(ValueError):
            facts._launcher(self.row, {"agentops": self.pin})

    def test_changed_or_escaping_target(self):
        self.link.unlink()
        self.link.symlink_to(self.target.parent)
        current = facts.Pin("b" * 64, None, (), facts._stamp(self.link.lstat()))
        with (
            self.assertRaises(ValueError),
            patch.object(facts, "_file", side_effect=AssertionError),
        ):
            facts._launcher(self.row, {"agentops": current})

    def test_nested_link_rejected(self):
        moved = self.exe.with_name("other")
        self.exe.rename(moved)
        self.exe.symlink_to(moved)
        with self.assertRaises(PermissionError):
            facts._launcher(self.row, {"agentops": self.pin})

    def test_replaced_while_measuring(self):
        def change(path):
            self.link.rename(self.link.with_name("old"))
            self.link.symlink_to(self.target)
            return "c" * 64

        with patch.object(facts, "_file", change), self.assertRaises(ValueError):
            facts._launcher(self.row, {"agentops": self.pin})
