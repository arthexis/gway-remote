"""Compatible release transitions never take or release the admission gate."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import PACKAGE_DIRECTORY


def load_stager():
    path = Path(__file__).resolve().parents[2] / "scripts/stage-mcp-runtime.py"
    spec = importlib.util.spec_from_file_location("compatible_runtime_stager", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CompatibleRuntimeTests(unittest.TestCase):
    def test_compatible_transition_preserves_admission_and_rollback(self):
        stager = load_stager()
        old, new, token = "a"*40, "b"*40, "c"*32
        for rollback in (False, True):
            with self.subTest(rollback=rollback), tempfile.TemporaryDirectory() as directory:
                prefix = Path(directory)
                for rev in (old, new):
                    package = prefix / "releases" / rev / "gway_remote"
                    package.mkdir(parents=True)
                    (package / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 1\n")
                    (package / "watchtower_exec_update_gate.py").write_text("# fixture\n")
                (prefix / "current").symlink_to("releases/" + old)
                calls = []

                def gate_call(root, record, operation):
                    calls.append(operation)
                    self.assertEqual(operation, "owner")
                    # An active coordination lease is not an upgrade blocker.
                    return {"frozen": False, "auxiliary": ["coordination"],
                            "auxiliary_not_ready": ["coordination"]}

                with patch.object(stager, "verify_release", return_value="d"*64), \
                     patch.object(stager, "gate_call", side_effect=gate_call):
                    record = stager.transition(prefix, "begin", new, token, previous=old)
                    self.assertEqual(record["phase"], "compatible")
                    stager.transition(prefix, "activate", new, token)
                    self.assertEqual(stager.current_revision(prefix), new)
                    if rollback:
                        stager.transition(prefix, "rollback", old, token)
                    selected = old if rollback else new
                    stager.transition(prefix, "finish", selected, token, verified=True)
                self.assertEqual(calls, ["owner"])
                self.assertEqual(stager.current_revision(prefix), selected)
                self.assertFalse((prefix / stager.JOURNAL).exists())

    def test_package_search_path_uses_resolved_release(self):
        import gway_remote
        self.assertEqual(gway_remote.__path__, [str(PACKAGE_DIRECTORY)])
        self.assertEqual(PACKAGE_DIRECTORY, PACKAGE_DIRECTORY.resolve())

    def test_missing_or_mismatched_epoch_not_compatible(self):
        stager = load_stager()
        old, new = "a"*40, "b"*40
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            for rev, value in ((old, 1), (new, 2)):
                package = prefix / "releases" / rev / "gway_remote"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = %d\n" % value)
            record = {"previous": old, "target": new}
            self.assertFalse(stager.compatible_transition(prefix, record))
            (prefix / "releases" / new / "gway_remote/__init__.py").unlink()
            self.assertFalse(stager.compatible_transition(prefix, record))
