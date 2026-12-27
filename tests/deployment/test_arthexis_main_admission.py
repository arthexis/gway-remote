import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("admission", ROOT / "scripts/arthexis-main-admission.py")
admission = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admission)
SHA = "a" * 40


class ArthexisMainAdmissionTests(unittest.TestCase):
    def fixture(self, *, override=None, moved=False):
        count = 0

        def get(path, query=None):
            nonlocal count
            if path == "branches/main":
                count += 1
                return {"commit": {"sha": "b" * 40 if moved and count > 1 else SHA}}
            name = path.split("/")[2]
            assert query["head_sha"] == SHA and query["event"] == "push"
            row = {"id": 1, "head_sha": SHA, "head_branch": "main", "event": "push",
                   "path": ".github/workflows/" + name, "status": "completed", "conclusion": "success"}
            rows = [row]
            if name == admission.WORKFLOWS[-1] and override is not None:
                rows = override(row)
            return {"workflow_runs": rows}
        return get

    def test_exact_four_successes(self):
        self.assertEqual(admission.admit(self.fixture()), SHA)

    def test_missing_run(self):
        self.assertIsNone(admission.admit(self.fixture(override=lambda row: [])))

    def test_reject_wrong_identity_or_incomplete(self):
        for key, value in (("head_sha", "b" * 40), ("head_branch", "other"),
                           ("event", "pull_request"), ("path", "other.yml"),
                           ("status", "in_progress"), ("conclusion", "failure"),
                           ("conclusion", "skipped")):
            with self.subTest(key=key, value=value):
                self.assertIsNone(admission.admit(self.fixture(
                    override=lambda row: [row, {**row, "id": 2, key: value}])))

    def test_superseded(self):
        self.assertIsNone(admission.admit(self.fixture(moved=True)))

    def test_workflow_is_main_only_and_has_no_pr_runner(self):
        workflow = (ROOT / ".github/workflows/arthexis-abb-auto.yml").read_text()
        import yaml
        spec = yaml.load(workflow, Loader=yaml.BaseLoader)
        self.assertEqual(set(spec["on"]), {"workflow_dispatch"})
        self.assertEqual(spec["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(set(spec["jobs"]), {"admission", "deploy"})
        gate = ("github.repository == 'arthexis/gway-remote' && github.ref == 'refs/heads/main' "
                "&& github.event_name == 'workflow_dispatch' && github.actor == 'arthexis'")
        self.assertEqual(spec["jobs"]["admission"]["if"], gate)
        self.assertEqual(spec["jobs"]["deploy"]["if"], gate +
                         " && needs.admission.result == 'success' && needs.admission.outputs.revision != ''")
        self.assertNotIn("pull_request", workflow)
        self.assertIn("runs-on: ubuntu-latest", workflow)
        self.assertIn("runs-on: [self-hosted, Linux, X64, ocpp-abb-1]", workflow)
        self.assertIn("needs.admission.result == 'success'", workflow)
        self.assertIn("group: ocpp-abb-1-deployment", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn('if [ "$current" != "$TARGET" ]', workflow)

    def test_preserve_reports_pin_without_resolving_its_upstream(self):
        import json
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("stage", ROOT / "scripts/stage-abb-deployments.py")
        stage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stage)
        pins = {"arthexis": SHA, "ocpp_reports": "b" * 40}
        existing = json.dumps({"schema": 1, "applications": {
            "arthexis": "c" * 40, "ocpp_reports": pins["ocpp_reports"]}}).encode()
        def fake(*args):
            if args[0] == "git":
                self.assertIn("arthexis/arthexis.git", args[-2])
                return SHA + "\trefs/heads/main"
            if args[0] == "ansible-inventory":
                return json.dumps({"remote_managed_repositories": [],
                                   "abb_deployment_repositories": ["arthexis", "ocpp-reports"]})
            if args[0] == "cat":
                return "watchtower"
            self.assertEqual(args[:3], ("systemctl", "is-active", "--quiet"))
            return ""
        def read(path, mode=None):
            return existing if path == stage.POLICY else b"fixture"
        with patch.object(stage, "run", side_effect=fake), \
                patch.object(stage, "read_root_file", side_effect=read), \
                patch("gway_remote.abb_deployment_policy.resolve", return_value={"revision": pins["ocpp_reports"]}), \
                patch.object(stage, "require_dir"), patch.object(stage, "mkdir"), \
                patch.object(stage.pwd, "getpwnam"), patch.object(stage, "atomic") as write:
            stage.stage(pins, apply=True, preserve_reports=True)
            paths = [call.args[0] for call in write.call_args_list]
            self.assertEqual(paths[-1], stage.POLICY)
            self.assertFalse(any("ocpp-reports" in str(path) for path in paths))
            self.assertEqual(json.loads(write.call_args_list[-1].args[1])["applications"], pins)
            with self.assertRaisesRegex(RuntimeError, "Reports policy changed"):
                stage.stage({**pins, "ocpp_reports": "d" * 40}, apply=True, preserve_reports=True)
