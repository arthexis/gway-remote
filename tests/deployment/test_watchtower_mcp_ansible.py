"""Watchtower MCP lifecycle must use the normal Ansible deploy entrypoint.

No automatic first-time enrollment, credential creation, Nginx public
exposure, or restarting other services.
"""
from pathlib import Path
import subprocess
import unittest

from tests.helpers.ansible_task_source import watchtower_source

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "deploy.sh"
PLAYBOOK = ROOT / "ansible/playbooks/watchtower-mcp.yml"


class WatchtowerMCPDeployContract(unittest.TestCase):
    def test_standard_deploy_calls_separate_mcp_ansible_when_enabled(self):
        text = WRAPPER.read_text()
        supervisor = (ROOT / "scripts/stage-mcp-runtime.py").read_text()
        helper = (ROOT / "gway_remote/deploy_entrypoint.py").read_text()
        handoff = (ROOT / "scripts/watchtower-mcp-transaction.sh").read_text()
        self.assertIn('. "$ROOT/scripts/watchtower-mcp-transaction.sh"', text)
        self.assertIn("ansible/playbooks/watchtower-mcp-supervisor.yml", handoff)
        self.assertNotIn("ansible/playbooks/watchtower-mcp.yml", text)
        self.assertIn("ansible/playbooks/watchtower-mcp.yml", supervisor)
        self.assertIn("--supervised-deploy", handoff)
        self.assertIn("ansible/playbook.yml", text)
        self.assertIn("/etc/gway-mcp-gateway/link.env", helper)
        self.assertIn('["systemctl", "is-enabled", "gway-mcp-link.service"]', helper)
        self.assertIn("GWAY_REMOTE_SKIP_MCP", helper)
        self.assertIn("operator_deploy_lock_acquire", text)
        self.assertLess(text.index("watchtower_mcp_transaction "), text.index('deploy_helper can-skip "$revision"'))
        outcome = subprocess.run(["sh", "-n", str(WRAPPER)], text=True, capture_output=True)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def test_mcp_ansible_scoped_to_isolated_runtime_and_oauth_service(self):
        text = watchtower_source(PLAYBOOK)
        for required in (
            "stage-mcp-runtime.py", "/opt/gway-mcp/current/run.py",
            "gway-mcp-link.service", "mcp_sha.stdout",
            "authorization_response_iss_parameter_supported",
            "mcp_original_target", "mcp_original_unit",
            "ansible.builtin.uri", "rescue:", "Journal exact releases",
            "Restore journal-bound previous pointer", "--operation", "--token", "--verified",
            "gway-mcp-gateway.service",
        ):
            self.assertIn(required, text)
        for forbidden in (
            "nginx", "gway-remote-mobile-api.service", "ocpp-csms",
            "ocpp-reports", "ssh-config", "authorized_keys",
            "gway-mcp-private-bridge.service",
            "link.env\n            content:", "state: enabled",
            "apt:", "pip:", "mv -Tf",
        ):
            self.assertNotIn(forbidden, text)

    def test_protected_inventory_verification_uses_task_local_become(self):
        # Do not chmod the auth directory or add the operator to a group
        # that also exposes the Watchtower bearer credential registry.
        text = watchtower_source(PLAYBOOK)
        verification = text.split(
            "- name: Verify dynamic inventory can read registered hosts", 1
        )[1].split("- name: Validate Ansible export", 1)[0]
        self.assertIn("become: true", verification)
        self.assertIn("/usr/local/sbin/gway-enrolled-inventory", verification)
        self.assertNotIn("mode:", verification)
        self.assertNotIn("group:", verification)
        self.assertNotIn("user:", verification)

    def test_never_starts_new_watchtower_on_bootstrap(self):
        text = WRAPPER.read_text()
        helper = (ROOT / "gway_remote/deploy_entrypoint.py").read_text()
        self.assertIn("not WATCHTOWER_LINK.is_file() or not WATCHTOWER_UNIT.is_file()", helper)
        self.assertNotIn("stage.sh", text)
        # Existing caller-specific Watchtower deployment is opt-in by state;
        # no first-time token issuance or Nginx route activation.
        yml = watchtower_source(PLAYBOOK)
        self.assertIn("Refuse first-time deployment", yml)
        self.assertIn("mcp_prerequisites.results[0].stat.isreg", yml)
        self.assertIn("mcp_prerequisites.results[2].stat.islnk", yml)


if __name__ == "__main__":
    unittest.main()
