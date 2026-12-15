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
                    self.assertEqual(record["phase"], "compatible")
                    return {"frozen": False, "auxiliary": []}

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

    def test_primary_owner_does_not_open_auxiliary_ledgers(self):
        from types import SimpleNamespace
        from gway_remote import watchtower_exec_update_gate as gate
        args = SimpleNamespace(operation="owner", token="c"*32, cutoff=None,
                               primary_only=True)
        with tempfile.TemporaryDirectory() as directory:
            ledger_path = Path(directory) / "requests.sqlite3"
            ledger_path.touch()
            with patch.object(gate.os, "geteuid", return_value=1234), \
                 patch.object(gate.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1234)), \
                 patch.object(gate, "DEFAULT_LEDGER", ledger_path), \
                 patch.object(gate, "RequestLedger") as ledger, \
                 patch.object(gate, "configured_auxiliary_ledgers") as aux:
                ledger.return_value.transition_owner_status.return_value = {"frozen": False}
                self.assertEqual(gate.run_operation(args), {"frozen": False, "auxiliary": []})
                aux.assert_not_called()
                args.operation = "thaw"
                with self.assertRaises(ValueError):
                    gate.run_operation(args)
                aux.assert_not_called()

    def test_profile_aware_primary_gate_never_opens_auxiliary_ledgers(self):
        from types import SimpleNamespace
        from gway_remote import watchtower_exec_update_gate as gate
        args = SimpleNamespace(operation="freeze", token="c"*32, cutoff=None,
                               primary_only=True, profile_aware=True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "requests.sqlite3"
            path.touch()
            with patch.object(gate.os, "geteuid", return_value=1234), \
                 patch.object(gate.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1234)), \
                 patch.object(gate, "DEFAULT_LEDGER", path), \
                 patch.object(gate, "RequestLedger") as ledger, \
                 patch.object(gate, "configured_auxiliary_ledgers") as aux:
                primary = ledger.return_value
                primary.freeze_for_legacy_transition.return_value = {"profile_rollback_ready": True}
                primary.transition_status.return_value = {"profile_rollback_ready": True}
                primary.transition_owner_status.return_value = {"frozen": True}
                for operation in ("freeze", "status", "thaw"):
                    args.operation = operation
                    self.assertEqual(gate.run_operation(args)["auxiliary"], [])
                primary.freeze_for_legacy_transition.assert_called_once_with(args.token, profile_aware=True)
                primary.thaw_admission.assert_called_once_with(args.token, profile_aware=True)
                aux.assert_not_called()

    def test_package_search_path_uses_resolved_release(self):
        import gway_remote
        self.assertEqual(gway_remote.__path__, [str(PACKAGE_DIRECTORY)])
        self.assertEqual(PACKAGE_DIRECTORY, PACKAGE_DIRECTORY.resolve())

    def test_forward_memory_transition_uses_owned_primary_only_journal(self):
        stager = load_stager()
        old, new, token = "a"*40, "b"*40, "c"*32
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            for rev, epoch, version in ((old, 1, 2), (new, 2, 3)):
                package = prefix / "releases" / rev / "gway_remote"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text(f"LIVE_PACKAGE_COMPATIBILITY = {epoch}\n")
                (package / "node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
                (package / "watchtower_exec_transport.py").write_text(f"WATCHTOWER_PROFILE_LEDGER_VERSION = {version}\n")
                (package / "watchtower_exec_update_gate.py").write_text("# fixture\n")
            (prefix / "current").symlink_to("releases/" + old)
            calls = []
            frozen = False

            def gate_call(root, record, operation):
                nonlocal frozen
                calls.append(operation)
                self.assertTrue(stager.memory_admission_transition(root, record))
                self.assertEqual(record["auxiliary"], [])
                if operation == "owner":
                    return {"frozen": frozen, "auxiliary": []}
                if operation == "freeze":
                    frozen = True
                if operation == "thaw":
                    frozen = False
                return {"profile_rollback_ready": True, "auxiliary": []}

            with patch.object(stager, "verify_release", return_value="d"*64), \
                 patch.object(stager, "gate_call", side_effect=gate_call):
                record = stager.transition(prefix, "begin", new, token, previous=old)
                self.assertEqual(record["phase"], "frozen")
                stager.transition(prefix, "activate", new, token)
                stager.transition(prefix, "finish", new, token, verified=True)
            self.assertIn("freeze", calls)
            self.assertIn("thaw", calls)
            self.assertFalse(frozen)
            self.assertFalse((prefix / stager.JOURNAL).exists())
            self.assertEqual(stager.current_revision(prefix), new)

    def test_incompatible_transition_rejected_without_touching_gate(self):
        stager = load_stager()
        old, new, token = "a"*40, "b"*40, "c"*32
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            for rev in (old, new):
                package = prefix / "releases" / rev / "gway_remote"
                package.mkdir(parents=True)
                (package / "watchtower_exec_update_gate.py").write_text("# fixture\n")
            (prefix / "current").symlink_to("releases/" + old)
            with patch.object(stager, "verify_release", return_value="d"*64), \
                 patch.object(stager, "gate_call") as gate:
                with self.assertRaisesRegex(RuntimeError, "explicit maintenance transition"):
                    stager.transition(prefix, "begin", new, token, previous=old)
                gate.assert_not_called()
            self.assertEqual(stager.current_revision(prefix), old)
            self.assertFalse((prefix / stager.JOURNAL).exists())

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
