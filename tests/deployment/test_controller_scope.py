"""No physical targets, credentials, SSH or service calls."""
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("scope", ROOT / "scripts/controller_scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)
TARGET = "d" * 40


class ControllerScopeTests(unittest.TestCase):
    def test_runtime_drift(self):
        self.assertTrue(scope.compatible(["docs/how.md", "tests/a", "scripts/controller_scope.py"]))
        for path in ("gway_remote/mobile.py", "ansible/new", "deploy.sh", "scripts/stage-mcp-runtime.py"):
            self.assertFalse(scope.compatible([path]))

    def test_verify_both_sides(self):
        controller = Mock()
        controller.EXECUTABLE.read_bytes.return_value = b"zip"
        for stage, expected in (("before", scope.BASE), ("after", TARGET)):
            controller.controller_evidence.return_value = {"installed_sha": expected}
            with patch.object(scope.subprocess, "run") as run, patch.object(
                    scope.subprocess, "check_output", return_value=b"tests/new\0"):
                scope.check(stage, TARGET, controller)
                self.assertEqual(run.call_args.args[0][-2:], ["--preserve-watchtower", scope.BASE])
                self.assertEqual(run.call_args.kwargs["env"]["GITHUB_SHA"], expected)
                self.assertTrue(all(call.kwargs["check"] for call in run.call_args_list))
                run.side_effect = subprocess.CalledProcessError(1, "git")
                with self.assertRaises(subprocess.CalledProcessError):
                    scope.check(stage, TARGET, controller)
        with patch.object(scope.subprocess, "run"), patch.object(
                scope.subprocess, "check_output", return_value=b""):
            controller.verified_noop.return_value = False
            for stage in ("before", "after"):
                with self.assertRaises(ValueError):
                    scope.check(stage, TARGET, controller)

    def test_local_lock_and_remote_exclusion(self):
        workflow = (ROOT / ".github/workflows/deploy-backend.yml").read_text()
        for name in ("watchtower-baseline", "deploy-watchtower-parallel", "deploy-watchtower-sequential", "verify"):
            job = workflow.split("\n  " + name + ":\n")[1].split("runs-on:")[0]
            self.assertIn("needs.admission.outputs.watchtower_deploy == 'true'", job)
        for mode in ("inspect", "finish-original"):
            self.assertIn("inputs.mode == '" + mode + "'", workflow)
        local = (ROOT / "scripts/deploy-backend-local.sh").read_text()
        sequence = ["operator_deploy_lock_acquire", "canary_deploy.py", "backend_publication.py",
                    "deploy-gway-001-only:true:false", "controller_scope.py before", "deploy(token=",
                    "gway001-mcp-runtime.yml", "controller_scope.py after"]
        offsets = [local.index(token) for token in sequence]
        self.assertEqual(offsets, sorted(offsets))
