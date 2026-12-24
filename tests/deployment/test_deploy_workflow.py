"""Regression checks for the consolidated appliance deployment contract."""
import pathlib
import re
import subprocess
import tempfile
import textwrap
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
            "  push:",
            "    branches: [main]",
            "github.ref == 'refs/heads/main'",
            'ref: ${{ github.sha }}',
            "scripts/deploy-backend-pair.py",
        ):
            with self.subTest(required=required):
                self.assertIn(required, self.workflow)
        for prohibited in ("workflow_run:", "unittest discover", "pytest"):
            with self.subTest(prohibited=prohibited):
                self.assertNotIn(prohibited, self.workflow)

    def test_hosted_admission_is_only_mutable_main_lookup(self):
        hosted, targets = self.workflow.split("\n  watchtower-baseline:\n", 1)
        self.assertEqual(hosted.count("gh api"), 1)
        self.assertIn('test "$TARGET_SHA" = "$(gh api', hosted)
        self.assertIn("steps.authorize.outputs.sha", hosted)
        self.assertIn("steps.authorize.outputs.attempt", hosted)
        self.assertNotIn("gh api", targets)
        self.assertNotIn("GH_TOKEN", targets)
        self.assertEqual(targets.count("Verify admitted local revision"), 6)
        self.assertEqual(targets.count('test "$(git rev-parse HEAD)" = "$ADMITTED_SHA"'), 6)
        self.assertEqual(targets.count('"$ADMITTED_ATTEMPT" == "$GITHUB_RUN_ATTEMPT"'), 6)
        verify = targets.split("\n  verify:\n", 1)[1].split("\n  summary:\n", 1)[0]
        self.assertLess(verify.index("Verify admitted local revision"), verify.index("deploy-backend-verify.sh"))

    def test_hosted_authorization_fails_closed_for_wrong_main_or_checkout(self):
        hosted = self.workflow.split("  watchtower-baseline:", 1)[0]
        body = textwrap.dedent(hosted.split("id: authorize", 1)[1].split("run: |\n", 1)[1])
        sha = "a" * 40
        for main, checkout, attempt, expected in (
                (sha, sha, "1", 0), ("b" * 40, sha, "1", 1),
                (sha, "b" * 40, "1", 1), ("", sha, "1", 1),
                (sha, sha, "", 1)):
            with self.subTest(main=main, checkout=checkout, attempt=attempt), tempfile.TemporaryDirectory() as directory:
                output = pathlib.Path(directory) / "output"
                output.touch()
                result = subprocess.run(["bash", "-c",
                    'git() { echo "$CHECKOUT"; }\ngh() { [ -n "$MAIN" ] && echo "$MAIN"; }\n' + body],
                    env={"CHECKOUT": checkout, "MAIN": main, "TARGET_SHA": sha,
                         "GITHUB_RUN_ATTEMPT": attempt, "GITHUB_OUTPUT": str(output)},
                    capture_output=True)
                self.assertEqual(result.returncode, expected)
                self.assertEqual(output.read_text(), f"sha={sha}\nattempt=1\n" if expected == 0 else "")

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
        self.assertIn("scripts/deploy-backend-pair.py --plan", self.workflow)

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

    def test_one_automatic_deployer(self):
        self.assertFalse(LEGACY.exists())
        self.assertIn('group: gway-001-deployment', self.workflow)


if __name__ == "__main__":
    unittest.main()
