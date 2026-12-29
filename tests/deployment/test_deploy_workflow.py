"""Regression checks for the consolidated appliance deployment contract."""
import pathlib
import re
import subprocess
import tempfile
import runpy
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEPLOY = ROOT / ".github/workflows/deploy-backend.yml"
LEGACY = ROOT / ".github/workflows/update-gway-001.yml"


class DeploymentWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = DEPLOY.read_text()
        cls.local = (ROOT / "scripts/deploy-backend-local.sh").read_text()

    def test_deploy_runs_on_main_and_never_repeats_pr_suite(self):
        for required in (
            "  workflow_dispatch:",
            "      revision:",
            "github.actor == 'arthexis'",
            "github.ref == 'refs/heads/main'",
            'ref: ${{ github.sha }}',
            "scripts/deploy-backend-pair.py",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.workflow)
        for prohibited in ("  push:", "workflow_run:", "unittest discover", "pytest"):
            with self.subTest(prohibited=prohibited):
                self.assertNotIn(prohibited, self.workflow)

    def test_hosted_admission_is_only_mutable_main_lookup(self):
        hosted, targets = self.workflow.split("\n  watchtower-baseline:\n", 1)
        self.assertIn("scripts/authorize-backend-release.py", hosted)
        self.assertIn("REQUESTED_SHA: ${{ inputs.revision }}", hosted)
        self.assertIn("actions: read", hosted)
        self.assertIn("pull-requests: read", hosted)
        self.assertIn("steps.authorize.outputs.sha", hosted)
        self.assertIn("steps.authorize.outputs.attempt", hosted)
        self.assertNotIn("gh api", targets)
        self.assertNotIn("GH_TOKEN", targets)
        self.assertEqual(targets.count("Verify admitted local revision"), 6)
        self.assertEqual(targets.count('test "$(git rev-parse HEAD)" = "$ADMITTED_SHA"'), 6)
        self.assertEqual(targets.count('"$ADMITTED_ATTEMPT" == "$GITHUB_RUN_ATTEMPT"'), 8)
        verify = targets.split("\n  verify:\n", 1)[1].split("\n  summary:\n", 1)[0]
        self.assertLess(verify.index("Verify admitted local revision"), verify.index("deploy-backend-verify.sh"))

    def test_hosted_authorization_fails_closed_for_wrong_main_or_checkout(self):
        authorize = runpy.run_path(str(ROOT / "scripts/authorize-backend-release.py"))["authorize"]
        sha = "a" * 40
        head = "b" * 40
        env = {"TARGET_SHA": sha, "REQUESTED_SHA": sha, "GITHUB_RUN_ATTEMPT": "1",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
               "GITHUB_REPOSITORY": "arthexis/gway-remote", "GITHUB_ACTOR": "arthexis",
               "GITHUB_TRIGGERING_ACTOR": "arthexis"}
        rows = {"branches/main": {"protected": True, "commit": {"sha": sha}},
                f"commits/{sha}/pulls?per_page=100": [
                    {"merge_commit_sha": sha, "merged_at": "yes", "base": {"ref": "main"}, "head": {"sha": head}}],
                f"git/commits/{sha}": {"tree": {"sha": "c"*40}},
                f"git/commits/{head}": {"tree": {"sha": "c"*40}},
                f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100":
                    {"total_count": 1, "workflow_runs": [
                        {"head_sha": head, "event": "pull_request", "run_number": 1, "run_attempt": 1,
                         "status": "completed", "conclusion": "success"}]}}
        self.assertEqual(authorize(env, sha, rows.__getitem__),
                         {"sha": sha, "attempt": "1", "deploy": "true", "watchtower_deploy": "true"})
        from unittest.mock import patch
        scoped = {**env, "REQUESTED_MODE": "deploy-gway-001-only", "INSPECTION_RUN": "123"}
        with patch.dict(authorize.__globals__, inspection=lambda run, target, get, now: "1234"):
            self.assertEqual(authorize(scoped, sha, rows.__getitem__),
                             {"sha": sha, "attempt": "1", "deploy": "true",
                              "watchtower_deploy": "false", "inspected_at": "1234"})
        with self.assertRaises(ValueError):
            authorize({**env, "REQUESTED_MODE": "deploy-gway-001-only"}, sha, rows.__getitem__)
        with self.assertRaises(ValueError):
            authorize({**env, "INSPECTION_RUN": "123"}, sha, rows.__getitem__)
        for protected in (None, False, "true"):
            branch = {"commit": {"sha": sha}, "protected": protected}
            with self.assertRaises(ValueError):
                authorize({**env, "REQUESTED_MODE": "deploy-gway-001-only"}, sha,
                          {**rows, "branches/main": branch}.__getitem__)
        for invalid in ({"REQUESTED_MODE": "deploy-gway-004-only"}, {"GITHUB_ACTOR": "other"},
                        {"GITHUB_TRIGGERING_ACTOR": "other"}, {"REQUESTED_SHA": head},
                        {"GITHUB_RUN_ATTEMPT": "0"}, {"REQUESTED_CORRELATION": "d" * 64}):
            with self.assertRaises(ValueError):
                authorize({**env, "REQUESTED_MODE": "deploy-gway-001-only", **invalid}, sha, rows.__getitem__)
        self.assertEqual(authorize({**env, "REQUESTED_MODE": "inspect"}, sha, rows.__getitem__),
                         {"sha": sha, "attempt": "1", "deploy": "false", "watchtower_deploy": "false"})
        self.assertEqual(authorize({**env, "REQUESTED_MODE": "finish-original",
                                    "REQUESTED_CORRELATION": "d" * 64}, sha, rows.__getitem__),
                         {"sha": sha, "attempt": "1", "deploy": "false", "watchtower_deploy": "false"})
        for mode, correlation in (("finish-original", ""), ("deploy", "d" * 64), ("inspect", "d" * 64)):
            with self.assertRaises(ValueError):
                authorize({**env, "REQUESTED_MODE": mode, "REQUESTED_CORRELATION": correlation},
                          sha, rows.__getitem__)
        for key, value in (("REQUESTED_MODE", "unknown"), ("GITHUB_EVENT_NAME","push"), ("REQUESTED_SHA",head),
                           ("GITHUB_RUN_ATTEMPT",""), ("GITHUB_ACTOR","other"),
                           ("GITHUB_TRIGGERING_ACTOR","other"), ("GITHUB_REF","refs/heads/feature")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                authorize({**env,key:value},sha,rows.__getitem__)
        with self.assertRaises(ValueError):
            authorize(env, head, rows.__getitem__)
        for key, replacement in (
            ("branches/main", {"commit":{"sha":head}}),
            (f"git/commits/{head}", {"tree":{"sha":"d"*40}}),
            (f"commits/{sha}/pulls?per_page=100", []),
            (f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100",
             {"total_count":0,"workflow_runs":[]})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                authorize(env,sha,{**rows,key:replacement}.__getitem__)

    def test_inspect_uses_only_watchtower_runner_and_fixed_read_only_mode(self):
        job = self.workflow.split("\n  inspect-watchtower:\n", 1)[1].split("\n  finish-watchtower-original:", 1)[0]
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", job)
        self.assertIn("inputs.mode == 'inspect'", job)
        self.assertIn("needs.admission.result == 'success'", job)
        for output in ("deploy", "watchtower_deploy"):
            self.assertIn(f"needs.admission.outputs.{output} == 'false'", job)
        self.assertIn("sudo -n /usr/bin/python3 -IB scripts/stage-mcp-runtime.py --inspect-watchtower", job)
        for text in ("--reconcile-watchtower", "systemctl start", "gway-001", "ansible-playbook"):
            self.assertNotIn(text, job)

    def test_manual_retirement_cannot_reenable_watcher(self):
        role = ROOT / "ansible/roles/gway_remote/tasks"
        task = (role / "auxiliary-manual-deploy.yml").read_text()
        self.assertIn("auxiliary-manual-deploy.yml", (role/"appliance-auxiliary.yml").read_text())
        self.assertIn("gway-remote-watch.timer", task)
        self.assertIn("enabled: false", task)
        self.assertIn("state: absent", task)
        self.assertIn("DropInPaths=", task)
        self.assertIn("gway_watch_idle", task)
        self.assertNotIn("enabled: true", task)
        self.assertFalse((ROOT/"deploy/systemd/gway-remote-watch.timer").exists())

    def test_dedicated_runner_and_guarded_order(self):
        jobs = dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)", self.workflow.split("jobs:\n", 1)[1], re.M | re.S))
        baseline = jobs["watchtower-baseline"]
        self.assertIn("needs: admission", baseline)
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", baseline)
        self.assertIn("needs.admission.outputs.watchtower_deploy == 'true'", baseline)
        self.assertIn("deploy-backend-base.sh watchtower", baseline)
        self.assertIn("healthy=false", baseline)
        self.assertLess(baseline.index("actions/checkout"), baseline.index("Verify admitted local revision"))
        self.assertIn("needs: [admission, watchtower-baseline]", jobs["plan"])
        self.assertIn("needs.watchtower-baseline.outputs.healthy", jobs["plan"])
        self.assertIn("always()", jobs["plan"])
        parallel = jobs["deploy-watchtower-parallel"]
        sequential = jobs["deploy-watchtower-sequential"]
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", parallel)
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", sequential)
        self.assertNotIn("deploy-local", parallel.split("    if:", 1)[0])
        self.assertIn("deploy-local", sequential.split("    if:", 1)[0])
        self.assertIn("parallel == 'true'", parallel)
        self.assertIn("parallel == 'false'", sequential)
        self.assertIn("needs.plan.result == 'success'", sequential)
        for job in (parallel, sequential):
            self.assertIn("bash scripts/deploy-backend-watchtower.sh", job)
            self.assertIn("GWAY_DEPLOY_PARALLEL:", job)
            self.assertNotIn("GWAY_WATCHTOWER_LOCAL", job)
        verify = jobs["verify"]
        for name in ("deploy-local", "deploy-watchtower-parallel", "deploy-watchtower-sequential"):
            self.assertIn(name, verify.split("    if:", 1)[0])
            self.assertIn(f"needs.{name}.result == 'success'", verify)
        self.assertIn("scripts/deploy-backend-pair.py --manual-plan", self.workflow)

    def test_installers_revalidate_admitted_revision(self):
        jobs = dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)", self.workflow.split("jobs:\n", 1)[1], re.M | re.S))
        for name in ("deploy-local", "deploy-watchtower-parallel", "deploy-watchtower-sequential"):
            guard = jobs[name].split("Revalidate", 1)[1]
            self.assertIn('git rev-parse HEAD', guard)
            self.assertNotIn('branches/main', guard)
            self.assertIn('releases/$PUSH_BEFORE', guard)
            self.assertIn('releases/$GITHUB_SHA', guard)
        remote = (ROOT / "scripts/watchtower-auto-deploy.sh").read_text()
        self.assertLess(remote.index("operator_deploy_lock_acquire\n"), remote.index("Watchtower baseline changed after admission"))
        self.assertLess(remote.index("Watchtower baseline changed after admission"), remote.index('watchtower_mcp_transaction "$tmp/source" "$sha"'))

    def test_joint_acceptance_checks_watchtower_again(self):
        verify = (ROOT / "scripts/deploy-backend-verify.sh").read_text()
        self.assertIn('StrictHostKeyChecking=yes', verify)
        self.assertIn('gway-mcp-link.service', verify)
        self.assertIn('gway-mcp-gateway.service', verify)
        self.assertIn('releases/$EXPECTED_SHA', verify)

    def test_summary_is_hosted_and_reports_all_outcomes(self):
        summary = self.workflow.split("\n  summary:\n", 1)[1]
        self.assertIn("runs-on: ubuntu-latest", summary)
        self.assertIn("if: always()", summary)
        self.assertNotIn("actions/checkout", summary)
        for job in ("admission", "watchtower-baseline", "plan", "deploy-local",
                    "deploy-watchtower-parallel", "deploy-watchtower-sequential", "verify"):
            self.assertIn(job, summary.split("    if:", 1)[0])
        for field in ("LOCAL_BASELINE", "REMOTE_BASELINE", "GITHUB_STEP_SUMMARY", "GITHUB_SHA"):
            self.assertIn(field, summary)

    def test_local_credential_reused(self):
        self.assertNotIn('secrets.GWAY_REMOTE_API_TOKEN', self.workflow)
        self.assertIn("token=local_api_token()", self.local)

    def test_transactional_deployment_module_is_invoked(self):
        self.assertIn("from gway_remote.deployment import deploy", self.local)
        self.assertIn("deploy(", self.local)
        # The installer callback now returns whether a deployment changed the
        # installed release. A verified no-op must still pass the health probe
        # while skipping the Mobile API restart.
        self.assertIn("def install():", self.local)
        self.assertIn('env["GWAY_REMOTE_DEPLOY_NOOP_FILE"] = str(marker)', self.local)
        self.assertIn('subprocess.run(["sh", "deploy.sh"], check=True, env=env, pass_fds=(9,))', self.local)
        self.assertIn('return not (marker.is_file() and marker.read_text().strip() == "skipped")',
                      self.local)
        self.assertIn('deploy(token=local_api_token(), install=install, revision=os.environ.get("GITHUB_SHA"),', self.local)
        self.assertIn("record_verified=lambda revision, digest: record_verified_deployment(", self.local)
        self.assertNotIn("systemctl enable", self.local)

    def test_one_manual_deployer(self):
        self.assertFalse(LEGACY.exists())
        self.assertNotIn('concurrency:', self.workflow)


if __name__ == "__main__":
    unittest.main()
