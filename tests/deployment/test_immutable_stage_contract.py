"""Contract for opt-in immutable stage-only GWay Remote release migration."""
from tests.support.integration_mode import ci_integration
from pathlib import Path
import shutil
import subprocess
import unittest
from tests.helpers.ansible_task_source import role_source

ROOT = Path(__file__).resolve().parents[2]
STAGE = ROOT / "ansible/playbooks/stage-release.yml"


class RemoteImmutableStageContract(unittest.TestCase):
    @ci_integration
    def test_stage_playbook_syntax(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("Ansible not installed")
        result = subprocess.run(
            ["ansible-playbook", "--syntax-check", "-i", "localhost,", str(STAGE)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stage_is_isolated_from_live_deployment(self):
        source = STAGE.read_text()
        self.assertIn("/opt/gway-remote", source)
        self.assertIn('releases/{{ remote_stage_commit.stdout }}', source)
        self.assertIn("stage-cli", source)
        self.assertIn("release_artifacts.py", source)
        self.assertIn("remote_stage_result.stdout | from_json", source)
        self.assertIn("NOT ACTIVATED", source)
        for forbidden in (
            "/usr/local/bin/gway-remote", "state: restarted",
            "systemd_service", "daemon_reload", "systemctl",
            "current", "previous", "/etc/gway-remote/",
            "gway-remote-mobile-api.service", "gway-remote-watch.timer",
        ):
            self.assertNotIn(forbidden, source)

    def test_staging_is_explicit_and_default_deploy_is_preserved(self):
        wrapper = (ROOT / "deploy.sh").read_text()
        self.assertIn("--stage-release", wrapper)
        self.assertIn("operator_deploy_lock_acquire", wrapper)
        self.assertIn("ansible/playbooks/stage-release.yml", wrapper)
        self.assertIn('ansible-playbook "$ROOT/ansible/playbook.yml"', wrapper)
        self.assertIn('deploy_helper record "$revision"', wrapper)
        self.assertIn("deployed-commit", (ROOT / "gway_remote/deploy_entrypoint.py").read_text())
        result = subprocess.run(["sh", "-n", str(ROOT / "deploy.sh")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_cli_and_api_provisioning_unchanged(self):
        source = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        self.assertIn("scripts/install-cli.sh", source)
        self.assertIn("/usr/local/bin/gway-remote", source)
        self.assertNotIn("stage-release.yml", source)
        workflow = (ROOT / "scripts/deploy-backend-local.sh").read_text()
        self.assertIn('["sh", "deploy.sh"]', workflow)
        self.assertNotIn("--stage-release", workflow)


if __name__ == "__main__":
    unittest.main()
