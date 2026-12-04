"""Authoritative mobile command admission and catalog contract."""
import unittest
from gway_remote import mobile

# This is deliberately independent of the implementation's OPERATIONS mapping.
# Review every addition to this list as an API exposure/security change.
EXPECTED_COMMANDS = frozenset({
    "status", "status-quick", "probe-csms", "lcd-message", "sound-play", "sound-motifs", "node-notification",
    "csms-view", "benchmark-echo",
    "codex-tasks", "codex-task", "codex-issues", "agent-issues", "agent-issues-page", "agent-history", "agent-status", "agent-observe", "agent-issue", "agent-preview",
    "odoo-quotations", "odoo-opportunities", "liturgia-read",
    "deployments-overview", "deployments-targets", "deployments-progress", "deployments-validate", "deployments-dispatch", "deployments-observe", "deployments-follow",
})
READ_ONLY = frozenset({
    "odoo-quotations", "odoo-opportunities", "liturgia-read",
    "status", "status-quick", "probe-csms", "sound-motifs",
    "csms-view", "benchmark-echo",
    "codex-tasks", "codex-task", "codex-issues", "agent-issues", "agent-issues-page", "agent-history", "agent-status", "agent-observe", "agent-preview",
    "deployments-overview", "deployments-targets", "deployments-progress", "deployments-validate", "deployments-observe", "deployments-follow",
})


class MobileCommandContractTests(unittest.TestCase):
    def test_exact_allowlist_and_metadata(self):
        commands = mobile.commands()
        names = [item["name"] for item in commands]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), EXPECTED_COMMANDS)
        self.assertEqual({item["name"] for item in commands if item["read_only"]}, READ_ONLY)
        self.assertTrue(all(isinstance(item["arguments"], dict) for item in commands))

    def test_rejects_unapproved_commands(self):
        for name in ("run", "deploy-batch", "logs", "reconcile", "report-bundle"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                mobile.execute(name, {})

    def test_retired_simulator_commands_are_not_advertised_or_executable(self):
        removed = ("simulator-discover", "simulator-start", "simulator-stop",
                   "simulator-status", "simulator-results")
        offered = {item["name"] for item in mobile.commands()}
        for name in removed:
            with self.subTest(command=name):
                self.assertNotIn(name, offered)
                with self.assertRaisesRegex(ValueError, "unknown_command"):
                    mobile.execute(name, {})
