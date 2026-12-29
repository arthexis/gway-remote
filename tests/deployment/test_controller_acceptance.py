"""Exercise actual workflow decisions and hosted summary without running installers."""
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOW = (Path(__file__).resolve().parents[2] / ".github/workflows/deploy-backend.yml").read_text()
LOCAL = WORKFLOW.split("\n  deploy-local:\n")[1].split("\n  deploy-watchtower-parallel:")[0]
SUMMARY = textwrap.dedent(WORKFLOW.split("\n  summary:\n")[1].split("        run: |\n")[1])


class Acceptance(unittest.TestCase):
    def test_explicit_dependency_statuses(self):
        guard = " ".join(LOCAL.split("    if: >-")[1].split("    runs-on:")[0].split())
        self.assertIn("needs: [admission, plan, watchtower-baseline]", LOCAL)
        self.assertEqual(guard, (
            "always() && !cancelled() && needs.admission.result == 'success' && "
            "needs.admission.outputs.deploy == 'true' && needs.plan.result == 'success' && "
            "((inputs.mode == 'deploy-gway-001-only' && needs.admission.outputs.watchtower_deploy == 'false' && "
            "needs.watchtower-baseline.result == 'skipped' && needs.plan.outputs.parallel == 'false') || "
            "(inputs.mode == 'deploy' && needs.admission.outputs.watchtower_deploy == 'true' && "
            "needs.watchtower-baseline.result == 'success')) && "
            "github.event_name == 'workflow_dispatch' && github.actor == 'arthexis' && "
            "github.triggering_actor == 'arthexis' && github.repository == 'arthexis/gway-remote' && "
            "github.ref == 'refs/heads/main'"))

    def test_receipt_follows_installer_and_verified_state(self):
        sequence = ["bash scripts/deploy-backend-local.sh", "id: receipt", "set -euo pipefail",
                    "if not verified_noop(Path.cwd(), sha)", 'os.readlink("/opt/gway-mcp/current")',
                    "controller=%s:%s:%s", '>> "$GITHUB_OUTPUT"']
        offset = 0
        for item in sequence:
            offset = LOCAL.index(item, offset) + len(item)
        self.assertIn("receipt: ${{ steps.receipt.outputs.controller }}", LOCAL)
        self.assertIn("RECEIPT: ${{ needs.deploy-local.outputs.receipt }}", WORKFLOW)

    def verify(self, success, **changes):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "summary"
            env = dict(REQUESTED_MODE="deploy-gway-001-only", DEPLOY="true", WATCHTOWER_DEPLOY="false",
                       ADMISSION="success", PLAN="success", LOCAL="success", MODE="false", BASELINE_JOB="skipped",
                       PARALLEL="skipped", SEQUENTIAL="skipped", VERIFY="skipped", GITHUB_SHA="a"*40,
                       GITHUB_RUN_ID="42", GITHUB_RUN_ATTEMPT="2", RECEIPT="a"*40+":42:2",
                       GITHUB_STEP_SUMMARY=str(path))
            result = subprocess.run(["bash", "-c", SUMMARY], env={**env, **changes}, capture_output=True)
            self.assertEqual(result.returncode, 0 if success else 1, (changes, result.stderr))
            if not success:
                self.assertIn("Deployment incomplete", path.read_text())

    def test_skipped_installation_or_missing_evidence_fails(self):
        self.verify(True)
        joint = dict(REQUESTED_MODE="deploy", WATCHTOWER_DEPLOY="true", BASELINE_JOB="success",
                     SEQUENTIAL="success", VERIFY="success")
        self.verify(True, **joint)
        self.verify(True, **{**joint, "MODE": "true", "PARALLEL": "success", "SEQUENTIAL": "skipped"})
        for mode in ({}, joint):
            for failure in [dict(LOCAL="skipped"), dict(LOCAL="cancelled"), dict(PLAN="failure"),
                            dict(RECEIPT=""), dict(RECEIPT="a"*40+":42:1"), dict(RECEIPT="b"*40+":42:2")]:
                self.verify(False, **{**mode, **failure})
        self.verify(False, **{**joint, "VERIFY": "skipped"})
        self.verify(False, **{**joint, "BASELINE_JOB": "skipped"})
        self.verify(False, SEQUENTIAL="success")
        self.verify(False, BASELINE_JOB="success")
        self.verify(False, WATCHTOWER_DEPLOY="true")
        self.verify(True, REQUESTED_MODE="inspect", DEPLOY="false", LOCAL="skipped", RECEIPT="")
