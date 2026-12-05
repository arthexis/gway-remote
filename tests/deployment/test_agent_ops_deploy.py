"""Agent Ops is a first-class appliance component but deployment never executes tasks."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from gway_remote import __main__ as cli
from gway_remote.reconcile import TARGETS
from gway_remote.best_effort import INSTALLERS


class AgentOpsDeploymentTests(unittest.TestCase):
    def test_catalog_and_validator(self):
        self.assertIn(("gway-agent-ops", "arthexis/gway-agent-ops"), TARGETS)
        self.assertEqual(INSTALLERS["gway-agent-ops"], "deploy_agent_ops")
        self.assertIn("agent-ops-deploy", cli.TASKS)
        cli.validate("agent-ops-deploy", "arthexis/gway-agent-ops", "a" * 40)
        for repository in ("arthexis/ocpp-csms", "other/agent-ops"):
            with self.assertRaises(ValueError):
                cli.validate("agent-ops-deploy", repository, "a" * 40)

    def test_batch_target_installer_declared(self):
        self.assertTrue(callable(cli.deploy_agent_ops))

    def test_auto_install_requires_exact_owner_mcp_receipt(self):
        sha = "a" * 40
        for evidence, valid in (
            ({"installed_sha": sha, "live_mcp_sha": sha}, True),
            ({"installed_sha": sha, "live_mcp_sha": "b" * 40}, False),
            ({"installed_sha": sha}, False),
        ):
            with (self.subTest(receipt=evidence),
                  patch.object(cli.subprocess, "check_output", return_value=sha),
                  patch.object(cli.subprocess, "run") as run,
                  patch.object(cli.Path, "is_file", return_value=True),
                  patch.object(cli, "_verify_agent_ops_release")):
                run.return_value = SimpleNamespace(stdout=json.dumps(evidence))
                if valid:
                    self.assertEqual(cli.deploy_agent_ops(sha, verify_live=True), sha)
                else:
                    with self.assertRaisesRegex(RuntimeError, "active revision not verified"):
                        cli.deploy_agent_ops(sha, verify_live=True)
                command, = [call.args[0] for call in run.call_args_list if call.args[0][0] == "sh"]
                self.assertEqual(command, ["sh", "./deploy.sh", "--expected-sha", sha, "--verify-live-mcp"])

    def test_deployment_is_not_agent_execution(self):
        import inspect
        source = inspect.getsource(cli.deploy_agent_ops)
        self.assertIn("git", source)
        self.assertIn("Agent Ops checkout SHA mismatch", source)
        self.assertIn("sh\", \"./deploy.sh", source)
        self.assertNotIn("os.replace", source)
        self.assertNotIn("venv", source)
        self.assertNotIn('["agent", "issue"', source)
        self.assertNotIn('["agent", "adopt"', source)


if __name__ == "__main__":
    unittest.main()
