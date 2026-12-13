"""The owner recovery path is fixed, bounded, and independent of MCP admission."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/watchtower-abort-partial.sh"
WORKFLOW = ROOT / ".github/workflows/watchtower-transition-recovery.yml"


class WatchtowerRecoveryTests(unittest.TestCase):
    def test_manual_owner_only_and_serialized_with_deployment(self):
        source = WORKFLOW.read_text()
        for value in ("on:\n  workflow_dispatch:", "github.actor == 'arthexis'",
                      "github.ref == 'refs/heads/main'", "github.repository == 'arthexis/gway-remote'",
                      "group: gway-001-appliance-report", "cancel-in-progress: false",
                      "runs-on: [self-hosted, Linux, ARM64, gway-001]",
                      "persist-credentials: false", "StrictHostKeyChecking=yes",
                      "gelectriic.com", "scripts/watchtower-abort-partial.sh"):
            self.assertIn(value, source)
        self.assertNotIn("secrets.", source)
        self.assertNotIn("push:", source)
        self.assertNotIn("pull_request:", source)

    def test_invalid_identity_rejected_without_ssh_or_sudo(self):
        self.assertEqual(subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True).returncode, 0)
        for args in ([], ["a"*40, "b"*40], ["a"*40, "b"*40, "c"*31],
                     ["a"*40, "b"*40, "g"*32], ["a"*40, "b"*39, "c"*32],
                     ["a"*40, "b"*40, "c"*32, "extra"], [";id", "b"*40, "c"*32]):
            with self.subTest(args=args):
                result = subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2)

    def test_existing_owner_lock_and_exact_recovery_only(self):
        source = SCRIPT.read_text()
        self.assertIn('flock -n 9', source)
        self.assertIn('= "$reviewed" ]', source)
        self.assertIn('--operation abort-partial --revision "$target" --token "$token" --verified', source)
        self.assertEqual(source.count("\nhealth\n"), 2)
        for forbidden in ("ansible-playbook", "systemctl restart", "systemctl enable",
                          "sqlite3", "chmod", "authorized_keys", "eval "):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
