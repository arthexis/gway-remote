"""Watchtower enrollment deployment stays separate from satellite/bootstrap flows."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from tests.support.ledger_migration_1359 import legacy_fixture

ROOT = Path(__file__).resolve().parents[2]


class TestWatchtowerEnrollmentAutoRefresh(unittest.TestCase):
    def test_auto_deploy_refreshes_only_existing_watchtower_enrollment(self):
        script = (ROOT / "scripts/watchtower-auto-deploy.sh").read_text()
        self.assertTrue("watchtower-enrollment-refresh.yml" in script)
        self.assertTrue(script.index('watchtower_mcp_transaction "$tmp/source" "$sha"') < script.index("watchtower-enrollment-refresh.yml"))
        play = (ROOT / "ansible/playbooks/watchtower-enrollment-refresh.yml").read_text()
        self.assertTrue("hosts: localhost" in play)
        self.assertTrue("Refuse to provision a new enrollment owner" in play)
        self.assertTrue("Require already-enabled enrollment service" in play)
        self.assertTrue("127.0.0.1" in play)
        self.assertIn("- enrollment_code.changed or enrollment_managed_dropin.changed", play)
        self.assertIn("- not (enrollment_maintenance_activation | bool)", play)
        self.assertIn("files/managed-bootstrap.conf", play)
        self.assertIn("50-managed-bootstrap.conf", play)
        self.assertIn("daemon_reload: true", play)
        self.assertTrue("register(" not in play)
        self.assertTrue("bootstrap_sessions" not in play)
        self.assertTrue("watchtower-enrollment-production.yml" not in script)

    def test_privileged_enrollment_commands_leave_checkout_cache_free(self):
        import yaml

        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            package = checkout / "gway_remote"
            shutil.copytree(ROOT / "gway_remote", package, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            ledger = checkout / "ledger.sqlite3"
            with closing(sqlite3.connect(ledger)) as db:
                legacy_fixture(db, policy=True)

            # Run the playbook argv in order, substituting only isolated storage.
            for play, count in (("enrollment-id-migration", 1), ("bootstrap-profile-migration", 1),
                                ("enrollment-id-preflight", 2), ("enrollment-refresh", 2)):
                path = ROOT / "ansible/playbooks" / f"watchtower-{play}.yml"
                tasks = yaml.safe_load(path.read_text())[0]["tasks"]
                commands = [task["ansible.builtin.command"] for task in tasks
                            if "--ledger" in task.get("ansible.builtin.command", {}).get("argv", [])]
                self.assertEqual(len(commands), count, play)
                for command in commands:
                    self.assertEqual(command["chdir"], "{{ enrollment_source }}")
                    argv = command["argv"].copy()
                    self.assertEqual(argv[:3], ["/usr/bin/python3", "-B", "-m"])
                    argv[argv.index("--ledger") + 1] = str(ledger)
                    if "--backup-dir" in argv:
                        argv[argv.index("--backup-dir") + 1] = tmp
                    result = subprocess.run(argv, cwd=checkout, env={}, capture_output=True, text=True, check=True)
                    self.assertEqual(result.stdout.strip(), "migrated" if "--apply" in argv else "current")
                    self.assertFalse(list(package.rglob("__pycache__")), play)
                    self.assertFalse(list(package.rglob("*.pyc")), play)
