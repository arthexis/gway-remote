"""No physical targets, credentials, SSH or service calls."""
import importlib.util
import runpy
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
    def test_witness(self):
        record = dict(schema="watchtower-recovery-inspection/v1", journal="absent",
                      active_runtime="verified", pointer=scope.GATEWAY)
        self.assertTrue(scope.witness(record))
        for key in record:
            self.assertFalse(scope.witness({**record, key: None}))
        self.assertFalse(scope.witness({**record, "pointer": scope.BASE}))
        self.assertTrue(scope.fresh("100", 1000))
        self.assertFalse(scope.fresh("100", 1001))
        self.assertFalse(scope.fresh("100", 99))

    def test_inspection_identity_and_age(self):
        inspection = runpy.run_path(str(ROOT / "scripts/authorize-backend-release.py"))["inspection"]
        owner = {"login": "arthexis"}
        run = dict(id=123, repository={"full_name": "arthexis/gway-remote"},
                   path=".github/workflows/deploy-backend.yml", event="workflow_dispatch",
                   head_branch="main", head_sha=TARGET, run_attempt=1, actor=owner, triggering_actor=owner,
                   status="completed", conclusion="success")
        steps = [dict(name=name, conclusion="success") for name in (
            "Inspect recovery without starting services", "Verified controller pair witness")]
        job = dict(name="inspect-watchtower", head_sha=TARGET, run_id=123, conclusion="success",
                   labels=["watchtower"], started_at="2026-01-01T00:00:00Z", steps=steps)
        now = 1767225600

        def validate(r=run, j=job, age=20):
            data = {"actions/runs/123": r, "actions/runs/123/attempts/1/jobs?per_page=100":
                    {"total_count": 1, "jobs": [j]}}
            return inspection("123", TARGET, data.__getitem__, now + age)

        self.assertEqual(validate(), str(now))
        for change in (dict(id=124), dict(head_sha=scope.BASE), dict(run_attempt=2), dict(event="push"),
                       dict(actor={"login": "other"}), dict(path="other"), dict(conclusion="failure")):
            with self.assertRaises(ValueError):
                validate(r={**run, **change})
        for change in (dict(steps=steps[:1]), dict(labels=[]), dict(run_id=456), dict(head_sha=scope.BASE),
                       dict(steps=[steps[0], {**steps[1], "conclusion": "skipped"}])):
            with self.assertRaises(ValueError):
                validate(j={**job, **change})
        for age in (-1, 901):
            with self.assertRaises(ValueError):
                validate(age=age)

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
                self.assertEqual(run.call_args.args[0][-2:], ["--preserve-watchtower", scope.GATEWAY])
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

    def test_scoped_preflight_receives_operator_bus(self):
        local = (ROOT / "scripts/deploy-backend-local.sh").read_text()
        preflight = local.split('python3 -IB scripts/controller_scope.py before')[0]
        setup = preflight.split('scripts/backend_publication.py controller "$GITHUB_SHA"\n')[1]
        setup = setup.split("scoped=false")[0]
        probe = setup + """
id_number="$(id -u)"
test "$XDG_RUNTIME_DIR" = "/run/user/$id_number"
test "$DBUS_SESSION_BUS_ADDRESS" = "unix:path=/run/user/$id_number/bus"
python3 -IB -c 'import os; assert os.environ["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=" + os.environ["XDG_RUNTIME_DIR"] + "/bus"'
"""
        for env in ({}, dict(XDG_RUNTIME_DIR="/stale", DBUS_SESSION_BUS_ADDRESS="invalid")):
            subprocess.run(["bash", "-eu", "-c", probe], env=env, check=True)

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
