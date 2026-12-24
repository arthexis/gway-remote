"""Hermetic guardrails for the fixed OCPP ABB deployment path."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/deploy-ocpp-abb-1.sh"
LOCAL = ROOT / "scripts/deploy-ocpp-abb-1-local.sh"
ADMISSION = ROOT / "scripts/ocpp-reports-abb-admission.sh"
ARTHEXIS = ROOT / "scripts/reconcile-arthexis-main.sh"
SHA = "a" * 40
WORKFLOW = ROOT / ".github/workflows/ocpp-abb-deploy.yml"


class OcppAbbDeployWorkflowTests(unittest.TestCase):
    def test_bash_syntax(self):
        for script in (SCRIPT, LOCAL, ADMISSION, ARTHEXIS):
            subprocess.run(["bash", "-n", str(script)], check=True)

    def test_fixed_ssh_target_and_remote_identity(self):
        script = SCRIPT.read_text()
        local = LOCAL.read_text()
        self.assertIn("StrictHostKeyChecking=yes", script)
        self.assertIn("ocpp-abb-1", script)
        self.assertIn('[[ "$(hostname -s)" == "gway-001" ]]', script)
        self.assertIn('[[ "$(hostname -s)" == "ocpp-abb-1" ]]', local)
        self.assertIn('[[ "$(id -un)" == "ubuntu" ]]', local)
        self.assertIn("git merge --ff-only FETCH_HEAD", local)
        self.assertIn("flock -n 9", local)
        self.assertIn("git status --porcelain", local)
        self.assertIn("./deploy.sh --watchtower", local)
        self.assertIn("  ./deploy.sh\n", local)
        self.assertNotIn("StrictHostKeyChecking=no", script)
        self.assertNotIn("ssh ", local)
        self.assertNotIn("ssh ", ARTHEXIS.read_text())
        self.assertIn("ocpp-abb-1-deploy.lock", local)

    def test_dispatch_cannot_choose_host_or_arbitrary_repository(self):
        workflow = WORKFLOW.read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        csms, reports = workflow.split("  reports-admission:", 1)
        reports = reports.split("  reports-deploy:", 1)[1]
        self.assertIn("inputs.repository == 'ocpp-csms'", csms)
        self.assertIn("runs-on: [self-hosted, Linux, ARM64, gway-001]", csms)
        self.assertIn("inputs.repository == 'ocpp-reports'", reports)
        self.assertIn("runs-on: [self-hosted, Linux, X64, ocpp-abb-1]", reports)
        self.assertIn("needs.reports-admission.result == 'success'", reports)
        self.assertNotIn("gway-001", reports)
        self.assertIn("group: ocpp-abb-1-deployment", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertIn("ocpp-csms", workflow)
        self.assertIn("ocpp-reports", workflow)
        self.assertIn("preview", workflow)
        self.assertIn("deploy", workflow)
        self.assertNotIn("pull_request_target:", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_read_modes_run_only_pinned_no_cutover_installer(self):
        for mode in ("csms-read-plan", "csms-read-apply"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                scripts = {
                    "hostname": 'echo "${TEST_ABB_HOST:-gway-001}"',
                    "id": 'echo ubuntu',
                    "ssh": 'export TEST_ABB_HOST=ocpp-abb-1; bash -s -- ocpp-csms "$TEST_MODE"',
                    "git": (
                        'shift 2; case "$1" in init|fetch) ;; '
                        'rev-parse) echo d085c572d8d64e4927493fb999fef21b941cc7cf ;; '
                        """show) case "$2" in FETCH_HEAD:deploy.sh) echo 'echo "$*"' ;; """
                        'FETCH_HEAD:ansible/playbooks/mcp-read-registration.yml) echo "[]";; *) exit 9;; esac;; '
                        '*) exit 9;; esac'
                    ),
                    "systemctl": 'test "$*" = "is-active --quiet ocpp-csms.service"',
                }
                for name, code in scripts.items():
                    path = root / name
                    path.write_text("#!/bin/sh\n" + code + "\n")
                    path.chmod(0o755)
                env = dict(os.environ, PATH=str(root) + ":" + os.environ["PATH"], TEST_MODE=mode)
                cmd = ["bash", str(SCRIPT), "ocpp-csms", mode]
                output = subprocess.run(cmd, check=True, text=True, capture_output=True, env=env).stdout
                call = next(line for line in output.splitlines() if line.startswith("--mcp-read-only "))
                self.assertTrue(call.startswith("--mcp-read-only ocpp-abb-1 49c01da7"))
                self.assertEqual(call.endswith(" --apply"), mode == "csms-read-apply")
                denied = subprocess.run(["bash", str(SCRIPT), "ocpp-reports", mode], env=env,
                                        capture_output=True, text=True)
                self.assertEqual(denied.returncode, 2)
                self.assertIn("requires ocpp-csms", denied.stderr)


if __name__ == "__main__":
    unittest.main()
