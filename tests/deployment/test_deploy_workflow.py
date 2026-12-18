"""Regression checks for the consolidated appliance deployment contract."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEPLOY = ROOT / ".github/workflows/deploy-backend.yml"
LEGACY = ROOT / ".github/workflows/update-gway-001.yml"


class DeploymentWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = DEPLOY.read_text()
        cls.local = (ROOT / "scripts/deploy-backend-local.sh").read_text()
        cls.legacy = LEGACY.read_text()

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

    def test_stale_revision_skips_install(self):
        self.assertEqual(self.workflow.count('test "$TARGET_SHA" = "$(gh api'), 5)

    def test_dedicated_runner_and_guarded_order(self):
        import yaml
        jobs = yaml.safe_load(self.workflow)["jobs"]
        parallel = jobs["deploy-watchtower-parallel"]
        sequential = jobs["deploy-watchtower-sequential"]
        self.assertEqual(parallel["runs-on"], ["self-hosted", "Linux", "watchtower"])
        self.assertEqual(sequential["runs-on"], parallel["runs-on"])
        self.assertNotIn("deploy-local", parallel["needs"])
        self.assertIn("deploy-local", sequential["needs"])
        self.assertIn("parallel == 'true'", parallel["if"])
        self.assertIn("parallel == 'false'", sequential["if"])
        self.assertIn("needs.plan.result == 'success'", sequential["if"])
        for job in (parallel, sequential):
            self.assertEqual(job["steps"][-1]["env"]["GWAY_WATCHTOWER_LOCAL"], "true")
        verify = jobs["verify"]
        for name in ("deploy-local", "deploy-watchtower-parallel", "deploy-watchtower-sequential"):
            self.assertIn(name, verify["needs"])
            self.assertIn(f"needs.{name}.result == 'success'", verify["if"])
        self.assertIn("scripts/deploy-backend-pair.py --plan", self.workflow)

    def test_installers_revalidate_admitted_revision(self):
        import yaml
        jobs = yaml.safe_load(self.workflow)["jobs"]
        for name in ("deploy-local", "deploy-watchtower-parallel", "deploy-watchtower-sequential"):
            steps = jobs[name]["steps"]
            guard = steps[-2]["run"]
            self.assertIn('git rev-parse HEAD', guard)
            self.assertIn('branches/main', guard)
            self.assertIn('releases/$PUSH_BEFORE', guard)
            self.assertIn('releases/$GITHUB_SHA', guard)
        remote = (ROOT / "scripts/watchtower-auto-deploy.sh").read_text()
        self.assertLess(remote.index("flock -n 9"), remote.index("Watchtower baseline changed after admission"))
        self.assertLess(remote.index("Watchtower baseline changed after admission"), remote.index('watchtower_mcp_transaction "$tmp/source" "$sha"'))

    def test_joint_acceptance_checks_watchtower_again(self):
        verify = (ROOT / "scripts/deploy-backend-verify.sh").read_text()
        self.assertIn('StrictHostKeyChecking=yes', verify)
        self.assertIn('gway-mcp-link.service', verify)
        self.assertIn('gway-mcp-gateway.service', verify)
        self.assertIn('releases/$EXPECTED_SHA', verify)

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
        self.assertIn('subprocess.run(["sh", "deploy.sh"], check=True, env=env)', self.local)
        self.assertIn('return not (marker.is_file() and marker.read_text().strip() == "skipped")',
                      self.local)
        self.assertIn('deploy(token=local_api_token(), install=install, revision=os.environ.get("GITHUB_SHA"),', self.local)
        self.assertIn("record_verified=lambda revision, digest: record_verified_deployment(", self.local)
        self.assertNotIn("systemctl enable", self.local)

    def test_one_automatic_deployer(self):
        self.assertNotIn('  push:', self.legacy)
        self.assertIn('if: ${{ false }}', self.legacy)
        self.assertIn('group: gway-001-appliance-report', self.workflow)


if __name__ == "__main__":
    unittest.main()
