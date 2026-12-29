"""Regression tests for the fixed recipe boundary; no remote execution."""
import unittest
from types import SimpleNamespace

from gway_remote.manual_deploy_recipe import recipe_argv, execute_recipe

SHA = "a" * 40


class RecipeTests(unittest.TestCase):
    def test_allowlisted_fixed_recipe(self):
        argv = recipe_argv("arthexis/ocpp-reports", "gway-001", SHA)
        self.assertEqual(argv[-1], SHA)
        self.assertEqual(argv[0], "/usr/local/libexec/gway-deploy-ocpp-reports-gway-001")

    def test_pilot_policy_and_executable_bindings(self):
        from gway_remote.manual_deploy_policy import validate_deployment
        repo = "arthexis/ocpp-reports"
        for node in ("gway-001", "ocpp-abb-1"):
            self.assertEqual(validate_deployment(repo, node, SHA),
                             {"repository": repo, "node": node, "revision": SHA})
            self.assertEqual(recipe_argv(repo, node, SHA),
                             ["/usr/local/libexec/gway-deploy-ocpp-reports-" + node, SHA])
            with self.assertRaises(ValueError):
                recipe_argv(repo, node, "main")
        for pair in ((repo, "gway-004"), ("arthexis/gway-remote", "gway-001")):
            for check in (validate_deployment, recipe_argv):
                with self.subTest(pair=pair, check=check), self.assertRaises(PermissionError):
                    check(*pair, SHA)

    def test_no_arbitrary_shell_or_revision(self):
        for repo, node, sha in (
            ("arthexis/ocpp-csms", "gway-001", SHA),
            ("arthexis/ocpp-reports", "gway-004", SHA),
            ("arthexis/ocpp-reports", "gway-001", "main"),
            ("arthexis/ocpp-reports", "gway-001", SHA + ";id"),
        ):
            with self.subTest(repo=repo, node=node, sha=sha):
                with self.assertRaises((ValueError, PermissionError)):
                    recipe_argv(repo, node, sha)

    def test_bounded_subprocess_and_receipt(self):
        observed = []
        def fake_run(argv, **kwargs):
            observed.append((argv, kwargs))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        result = execute_recipe("arthexis/ocpp-reports", "gway-001", SHA, run=fake_run)
        self.assertEqual(result["state"], "succeeded")
        self.assertFalse(observed[0][1]["shell"])
        self.assertEqual(observed[0][1]["timeout"], 600)
