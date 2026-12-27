"""Exercise Remote workloads through the parser and actual local policy."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from gway_remote import __main__ as cli
from gway_remote.deployment_policy import INVENTORY

SHA = "a" * 40
TASKS = {
    "lcd-sound-deploy": "gway-lcd-sound",
    "ocpp-csms-deploy": "ocpp-csms",
    "ocpp-reports-deploy": "ocpp-reports",
    "agent-ops-deploy": "gway-agent-ops",
    "ap-kiosk-deploy": "gway-ap-kiosk",
    "rfid-deploy": "gway-rfid",
    "bastion-deploy": "gway-bastion",
}


class RunInventoryTests(unittest.TestCase):
    def setUp(self):
        self.host = self.enterContext(patch("socket.gethostname", return_value="gway-001"))
        self.inventory = self.enterContext(patch("subprocess.run"))
        self.enterContext(patch("gway_remote.best_effort.read_attempt"))
        self.head = self.enterContext(patch("gway_remote.best_effort.main_head", return_value=SHA))
        self.ci = self.enterContext(patch("gway_remote.github_state.ci_for_head", return_value="success"))
        self.publication = self.enterContext(patch("gway_remote.best_effort.component_publication"))
        self.enterContext(patch("gway_remote.best_effort._check_publication"))
        self.attempt = self.enterContext(patch("gway_remote.best_effort._run_locked_attempt",
                                               return_value={"status": "installed"}))

    def invoke(self, repository, task="lcd-sound-deploy", sha=SHA):
        argv = ["gway-remote", "run", task, "--repository", repository, "--sha", sha]
        with patch("sys.argv", argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli.main()

    def test_once_per_validated_deployment(self):
        for task, key in TASKS.items():
            for repository in (key, "arthexis/" + key):
                with self.subTest(task=task, repository=repository):
                    self.inventory.reset_mock()
                    self.attempt.reset_mock()
                    self.inventory.return_value.stdout = json.dumps({"remote_managed_repositories": [key]})
                    self.invoke(repository, task)
                    self.inventory.assert_called_once_with(
                        ["ansible-inventory", "-i", str(INVENTORY), "--host", "gway-001"],
                        check=True, capture_output=True, text=True, timeout=15)
                    self.attempt.assert_called_once()
                    self.assertEqual(self.attempt.call_args.args[:2], (key, SHA))

    def test_invalid_inputs_stop_before_inventory(self):
        for repo, sha in (("other/gway-lcd-sound", SHA), ("arthexis/ocpp-csms", SHA),
                          ("unknown", SHA), ("gway-lcd-sound", "main"), ("gway-lcd-sound", "z" * 40)):
            with self.subTest(repo=repo, sha=sha), self.assertRaises(SystemExit):
                self.invoke(repo, sha=sha)
        self.inventory.assert_not_called()
        self.head.assert_not_called()
        self.publication.assert_not_called()

    def test_local_denial_precedes_remote_checks(self):
        self.host.return_value = "gway-002"
        with self.assertRaises(SystemExit):
            self.invoke("arthexis/gway-lcd-sound")
        self.inventory.assert_not_called()
        self.host.return_value = "gway-001"
        self.inventory.return_value.stdout = '{"remote_managed_repositories":["ocpp-csms"]}'
        with self.assertRaises(SystemExit):
            self.invoke("arthexis/gway-lcd-sound")
        self.inventory.side_effect = FileNotFoundError()
        with self.assertRaises(SystemExit):
            self.invoke("arthexis/gway-lcd-sound")
        self.head.assert_not_called()
        self.ci.assert_not_called()
        self.publication.assert_not_called()
        self.attempt.assert_not_called()
