"""Hermetic checks for exact-main Reports staging and broker receipt selection."""
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
SHA, OLD, ART = "a" * 40, "b" * 40, "c" * 40


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


request = load("abb-reports-request")
stage = load("stage-abb-deployments")


class ReportsReconcileTests(unittest.TestCase):
    def receipt(self, rid, *, revision=SHA, state="succeeded", app=request.APP):
        return {"application": app, "request_id": rid, "revision": revision,
                "state": state, "exit_code": 0 if state == "succeeded" else 4,
                "cleanup_verified": state in {"succeeded", "failed"}}

    def test_new_exact_main_stages_once_and_active_main_only_reconciles(self):
        rid = request.request_id(SHA)
        self.assertEqual(request.select({}, SHA, OLD), (rid, "stage"))
        self.assertEqual(request.select({}, SHA, SHA), (rid, "reconcile"))
        old = "1" * 32
        self.assertEqual(request.select({old: self.receipt(old, revision=OLD, state="failed")}, SHA, OLD),
                         (rid, "stage"))
        self.assertEqual(request.select({rid: self.receipt(rid, state="running")}, SHA, OLD),
                         (rid, "observe"))
        self.assertEqual(request.select({rid: self.receipt(rid)}, SHA, SHA), (rid, "reconcile"))

    def test_reject_uncertain_failed_duplicate_and_wrong_binding(self):
        rid = request.request_id(SHA)
        for state in ("failed", "uncertain"):
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                request.select({rid: self.receipt(rid, state=state)}, SHA, OLD)
        with self.assertRaises(RuntimeError):
            request.select({rid: self.receipt(rid)}, SHA, OLD)
        with self.assertRaises(RuntimeError):
            request.select({rid: self.receipt(rid, revision=OLD)}, SHA, OLD)
        with self.assertRaises(RuntimeError):
            request.select({rid: self.receipt(rid, app="arthexis")}, SHA, OLD)
        other = "9" * 32
        with self.assertRaises(RuntimeError):
            request.select({other: self.receipt(other, revision=OLD, state="running")}, SHA, OLD)
        with self.assertRaises(RuntimeError):
            request.select({rid: self.receipt(rid), other: self.receipt(other)}, SHA, SHA)

    def test_pinned_broker_invocation_and_observation_never_relaunch(self):
        rid = request.request_id(SHA)
        service = Mock()
        service.preview.return_value = {"revision": SHA}
        service.accept.return_value = self.receipt(rid, state="running")
        service.request_status.return_value = self.receipt(rid)
        request.run(service, SHA, rid, "stage", sleep=lambda _: None)
        service.accept.assert_called_once_with("ocpp_reports", rid, expected_revision=SHA)
        service.accept.reset_mock()
        request.run(service, SHA, rid, "observe", sleep=lambda _: None)
        service.accept.assert_not_called()
        service.preview.return_value = {"revision": OLD}
        with self.assertRaisesRegex(RuntimeError, "not bound"):
            request.run(service, SHA, rid, "stage", sleep=lambda _: None)
        service.accept.assert_not_called()

    def test_stage_reports_only_preserves_exact_arthexis_recipe_and_pin(self):
        pins = {"arthexis": ART, "ocpp_reports": SHA}
        installed = json.dumps({"schema": 1, "applications": {
            "arthexis": ART, "ocpp_reports": OLD}}).encode()

        def fake(*args):
            if args[0] == "git":
                self.assertIn("arthexis/ocpp-reports.git", args[-2])
                return SHA + "\trefs/heads/main"
            if args[0] == "ansible-inventory":
                return json.dumps({"remote_managed_repositories": [],
                                   "abb_deployment_repositories": ["arthexis", "ocpp-reports"]})
            if args[0] == "cat":
                return "watchtower"
            self.assertEqual(args[:3], ("systemctl", "is-active", "--quiet"))
            return ""

        def read(path, mode=None):
            return installed if path == stage.POLICY else b"fixture"

        with patch.object(stage, "run", side_effect=fake), \
                patch.object(stage, "read_root_file", side_effect=read), \
                patch("gway_remote.abb_deployment_policy.resolve", return_value={"revision": ART}), \
                patch.object(stage, "require_dir"), patch.object(stage, "mkdir"), \
                patch.object(stage.pwd, "getpwnam"), patch.object(stage, "atomic") as write:
            stage.stage(pins, apply=False, preserve_arthexis=True)
            write.assert_not_called()
            stage.stage(pins, apply=True, preserve_arthexis=True)
            paths = [call.args[0] for call in write.call_args_list]
            self.assertEqual(paths, [stage.ROOT / "ocpp-reports" / SHA / "deploy.sh", stage.POLICY])
            self.assertEqual(json.loads(write.call_args_list[-1].args[1])["applications"], pins)
            write.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "Arthexis policy changed"):
                stage.stage({**pins, "arthexis": OLD}, apply=True, preserve_arthexis=True)
            write.assert_not_called()
            with self.assertRaises(ValueError):
                stage.stage(pins, apply=True, preserve_arthexis=True, preserve_reports=True)

    def test_owner_workflow_consumes_hosted_admission_before_only_reports_reconcile(self):
        w = (ROOT / ".github/workflows/ocpp-abb-deploy.yml").read_text()
        deploy = w.split("  reports-deploy:", 1)[1]
        self.assertIn("github.actor == 'arthexis'", deploy)
        self.assertIn("needs.reports-admission.result == 'success'", deploy)
        hosted = w.split("  reports-admission:", 1)[1].split("  reports-deploy:", 1)[0]
        self.assertIn("runs-on: ubuntu-latest", hosted)
        self.assertLess(hosted.index("ocpp-reports-abb-admission.sh"), hosted.index(">> \"$GITHUB_OUTPUT\""))
        self.assertNotIn("ocpp-reports-abb-admission.sh", deploy)
        self.assertNotIn("GH_TOKEN", deploy)
        self.assertNotIn("git ls-remote", deploy)
        self.assertIn("needs.reports-admission.outputs.reports_sha", deploy)
        self.assertIn("needs.reports-admission.outputs.mode", deploy)
        self.assertIn("needs.reports-admission.outputs.gway_sha", deploy)
        self.assertNotIn("inputs.expected_reports_sha", deploy)
        self.assertLess(deploy.index('test "$ADMITTED_GWAY_SHA" = "$GITHUB_SHA"'), deploy.index("reconcile-reports-main.sh"))
        self.assertIn("ocpp-reports preview", deploy)
        self.assertNotIn("pull_request_target:", w)
        s = (ROOT / "scripts/reconcile-reports-main.sh").read_text()
        self.assertIn("--preserve-arthexis", s)
        self.assertIn("ocpp-abb-1-deploy.lock", s)
        self.assertIn("flock -u 9", s)
        self.assertLess(s.index('"${stage[@]}" --apply'), s.index("flock -u 9"))
        self.assertLess(s.index("flock -u 9"), s.index('run "$target" "$rid" "$action"'))
        self.assertIn("csms_before", s)
        subprocess.run(["bash", "-n", str(ROOT / "scripts/reconcile-reports-main.sh")], check=True)
