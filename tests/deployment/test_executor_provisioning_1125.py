"""P3.2: ordinary deployment is not an executor-identity migration."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote import executor_provisioning as p
from gway_remote import node_exec_identity as identity
from gway_remote import wireguard_satellite as bootstrap
from tests.helpers.ansible_task_source import role_source

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/gway_remote/tasks"


def account(name):
    users = {"alice": 1000, "bob": 1001, "gway-exec": 998, "gway-relay": 997, "root": 0}
    if name not in users:
        raise KeyError(name)
    return SimpleNamespace(pw_name=name, pw_uid=users[name])


class OrdinaryProvisioningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.policy = self.root / "executor-identity.json"
        for name, value in (
            ("EXECUTOR_POLICY", self.policy), ("LEGACY_STATE", self.root / "legacy"),
            ("OPERATOR_STATE_PARENT", self.root),
            ("RELAY_SSH", self.root / "relay-ssh"), ("RELAY_SUDO", self.root / "relay-sudo"),
        ):
            self.enterContext(patch.object(p, name, value))
        self.enterContext(patch("pwd.getpwnam", side_effect=account))
        self.enterContext(patch.object(p, "_root_exists", return_value=True))
        self.enterContext(patch.object(p, "read_identity_transition", side_effect=lambda path:
                                      identity.read_identity_transition(path, expected_uid=os.getuid())))
        # Root metadata assertions are exercised by the real journal reader
        # and existing policy tests; simulate root-owned lock on any CI UID.
        actual_fstat = os.fstat
        self.enterContext(patch.object(p.os, "fstat", side_effect=lambda fd:
            SimpleNamespace(st_uid=0 if Path(f"/proc/self/fd/{fd}").resolve().name == ".package-install.lock"
                            else actual_fstat(fd).st_uid,
                            st_mode=actual_fstat(fd).st_mode, st_size=actual_fstat(fd).st_size)))
        self.current = None
        self.read = self.enterContext(patch.object(p, "_read_policy", side_effect=lambda: self.current))
        self.write = self.enterContext(patch.object(p, "persist_executor_user",
                                                   side_effect=self._persist))

    def _persist(self, user, *, policy):
        self.assertEqual(policy, self.policy)
        self.assertIsNone(self.current)
        self.current = user
        return True

    def test_fresh_operator_selects_once_and_binds_without_legacy_account(self):
        with patch.object(p, "_legacy_account_exists", return_value=False):
            selection = p.plan(self.root, "alice", "")
        self.assertEqual(selection, {"user": "alice", "existing": False,
                                     "legacy_required": False, "relay_present": False})
        self.read.assert_called_once()
        with patch.object(p, "select_executor_user", side_effect=AssertionError("second selection")):
            self.assertTrue(p.bind(self.root, selection))
            p.verify(self.root, "alice")
        self.write.assert_called_once_with("alice", policy=self.policy)

    def test_existing_operator_policy_never_rewritten(self):
        self.current = "alice"
        selection = p.plan(self.root, "bob", "")
        self.assertEqual(selection["user"], "alice")
        self.assertTrue(selection["legacy_required"])
        self.assertFalse(p.bind(self.root, selection))
        self.write.assert_not_called()
        with self.assertRaises(PermissionError):
            p.plan(self.root, "bob", "bob")

    def test_legacy_evidence_preserves_ledger_and_rejects_override(self):
        p.LEGACY_STATE.mkdir()
        ledger = p.LEGACY_STATE / "jobs.sqlite3"
        ledger.write_bytes(b"retained receipts")
        with self.assertRaises(PermissionError):
            p.plan(self.root, "alice", "alice")
        selection = p.plan(self.root, "alice", "")
        self.assertEqual(selection["user"], "gway-exec")
        self.assertTrue(p.bind(self.root, selection))
        self.assertEqual(ledger.read_bytes(), b"retained receipts")

    def test_missing_policy_on_installed_receiver_is_not_fresh(self):
        (self.root / "gway_remote").mkdir()
        with self.assertRaises(PermissionError):
            p.plan(self.root, "alice", "")

    def test_orphaned_operator_ledger_prevents_binding_any_identity(self):
        storage = self.root / "gway-remote-exec-bob"
        storage.mkdir()
        receipt = storage / "jobs.sqlite3"
        receipt.write_bytes(b"historical receipts")
        for legacy in (False, True):
            if legacy:
                p.LEGACY_STATE.mkdir()
            with self.assertRaises(PermissionError):
                p.plan(self.root, "alice", "")
        with patch.object(bootstrap, "read_executor_policy", return_value=None):
            with self.assertRaises(PermissionError):
                bootstrap.resolve_executor_user(
                    "alice", policy=self.policy, legacy_state=p.LEGACY_STATE,
                    legacy_relay=p.RELAY_SSH, legacy_sudo=p.RELAY_SUDO,
                    install_root=self.root, operator_state_parent=self.root,
                )
        self.assertEqual(receipt.read_bytes(), b"historical receipts")
        self.write.assert_not_called()

    def test_new_legacy_evidence_invalidates_unbound_operator_plan(self):
        selection = p.plan(self.root, "alice", "")
        p.LEGACY_STATE.mkdir()
        with self.assertRaises(PermissionError):
            p.bind(self.root, selection)
        self.write.assert_not_called()

    def test_disappearing_or_concurrently_created_policy_fails_closed(self):
        self.current = "alice"
        selection = p.plan(self.root, "alice", "")
        for self.current in (None, "bob"):
            with self.assertRaises(PermissionError):
                p.bind(self.root, selection)
        self.current = None
        selection = p.plan(self.root, "alice", "")
        self.current = "bob"
        with self.assertRaises(PermissionError):
            p.bind(self.root, selection)
        self.write.assert_not_called()

    def test_pending_or_inconsistent_journal_refuses_ordinary_deploy(self):
        self.current = "alice"
        path = self.root / p.JOURNAL
        record = {"previous": "gway-exec", "target": "alice", "selected": "alice",
                  "token": "a" * 32, "phase": "pending"}
        for phase, selected, permitted in (
            ("pending", "gway-exec", False), ("complete", "gway-exec", False),
            ("rolled_back", "alice", False), ("complete", "alice", True),
        ):
            with self.subTest(phase=phase, selected=selected):
                record.update(phase=phase, selected=selected)
                path.write_text(json.dumps(record))
                path.chmod(0o600)
                if permitted:
                    self.assertFalse(p.bind(self.root, p.plan(self.root, "bob", "")))
                else:
                    with self.assertRaises(PermissionError):
                        p.plan(self.root, "bob", "")
        self.assertEqual(json.loads(path.read_text()), record)
        self.write.assert_not_called()

    def test_unsafe_journal_and_incomplete_relay_refused(self):
        self.current = "alice"
        p.RELAY_SSH.touch()
        with self.assertRaises(PermissionError):
            p.plan(self.root, "alice", "")
        p.RELAY_SUDO.touch()
        self.assertTrue(p.plan(self.root, "alice", "")["relay_present"])
        (self.root / p.JOURNAL).symlink_to(self.root / "missing")
        with self.assertRaises(OSError):
            p.plan(self.root, "alice", "")

    def test_existing_legacy_storage_without_account_fails_closed(self):
        self.current = "alice"
        p.LEGACY_STATE.mkdir()
        with patch.object(p, "_legacy_account_exists", return_value=False):
            with self.assertRaises(PermissionError):
                p.plan(self.root, "alice", "")

    def test_bootstrap_legacy_account_only_for_legacy_rollback_or_pilot(self):
        with patch("pwd.getpwnam", side_effect=KeyError), patch("os.path.lexists", return_value=False):
            self.assertFalse(bootstrap.legacy_executor_needed("alice", "gway-002"))
            self.assertTrue(bootstrap.legacy_executor_needed("alice", "gway-001"))
            self.assertTrue(bootstrap.legacy_executor_needed("gway-exec", "gway-002"))
        self.assertTrue(bootstrap.legacy_executor_needed("alice", "gway-005"))
        with patch("pwd.getpwnam", side_effect=KeyError), patch("os.path.lexists", return_value=True):
            with self.assertRaises(PermissionError):
                bootstrap.legacy_executor_needed("alice", "gway-001")


class OrdinaryTaskContractTests(unittest.TestCase):
    def test_ordinary_role_uses_one_selected_pass_and_never_cutover(self):
        source = role_source(ROLE / "main.yml")
        converge = (ROLE / "node-exec-converge.yml").read_text()
        self.assertEqual(source.count("--ordinary-plan"), 1)
        self.assertEqual(source.count("include_tasks: node-exec-selected-prerequisites.yml"), 1)
        self.assertLess(source.index("--ordinary-bind"), source.index("node-exec-selected-prerequisites.yml"))
        self.assertLess(source.index("node-exec-selected-prerequisites.yml"),
                        source.index("--expected-executor"))
        self.assertNotIn("node-exec-select.yml", source)
        for denied in ("executor-identity-transition.py", "verify-exec-cutover.py",
                       "/etc/sudoers.d/gway-exec-relay", "state: reloaded"):
            self.assertNotIn(denied, source + converge)
        self.assertIn("--ordinary-verify", converge)
        self.assertIn("require_account()", converge)
        self.assertIn("gway_remote_executor_plan.legacy_required | bool or ansible_hostname in gway_remote_controller_hosts", source)
        self.assertEqual(converge.count("(ansible_hostname | default('')) in gway_remote_controller_hosts"), 3)
        self.assertIn("ALL=(gway-exec) NOPASSWD:", converge)
        self.assertIn("node-exec-guide.yml", source)
        self.assertIn("node-exec-select.yml", (ROOT / "ansible/abb-relay.yml").read_text())

    def test_shared_guide_uses_selected_identity(self):
        guide = (ROLE / "node-exec-guide.yml").read_text()
        self.assertIn("gway_remote_exec_run_user", guide)
        self.assertNotIn("gway_remote_exec_user", guide)
        self.assertIn("owner: root", guide)
        self.assertIn("/usr/local/libexec/gway-remote-tools/guide", guide)
