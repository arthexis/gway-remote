"""#617 regression: the old 001 inventory is not executor identity authority.

New and existing installations share a root-owned node-local identity; an
operator may not force an upgrade migration through an inventory hostvar.
"""
from pathlib import Path
import unittest
from tests.helpers.ansible_task_source import role_source
from unittest.mock import patch

from gway_remote import deploy_entrypoint

ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT / "ansible/roles/gway_remote/tasks/main.yml"
SELECT = ROOT / "ansible/roles/gway_remote/tasks/node-exec-select.yml"
DEFAULTS = ROOT / "ansible/roles/gway_remote/defaults/main.yml"
DEPLOY = ROOT / "deploy.sh"


class ProvisionedIdentityAnsibleTests(unittest.TestCase):
    def test_runner_is_real_nonroot_deploy_invoker(self):
        deploy = DEPLOY.read_text()
        self.assertIn('deploy_helper preflight "$@"', deploy)
        with patch.object(deploy_entrypoint.os, "getuid", return_value=0), \
                patch.object(deploy_entrypoint.shutil, "which") as which:
            with self.assertRaises(deploy_entrypoint.DeploymentError) as caught:
                deploy_entrypoint.preflight([])
            self.assertEqual(caught.exception.code, 1)
            which.assert_not_called()
        self.assertIn('-e "gway_remote_runner_user=$(id -un)"', deploy)
        self.assertIn("gway_remote_runner_user: \"\"", DEFAULTS.read_text())
        self.assertIn("gway_remote_executor_override: \"\"", DEFAULTS.read_text())

    def test_persisted_policy_precedes_mutation_and_inventory_pilot_is_not_authority(self):
        role = role_source(MAIN)
        self.assertIn("scripts/resolve-executor-user.py", role)
        self.assertIn("gway_remote_resolved_executor_user", role)
        self.assertLess(role.index("Resolve node-local executor identity before provisioning"),
                        role.index("node-exec-prepare.yml"))
        self.assertLess(role.index("gway_remote_resolved_executor_user"),
                        role.index("node-exec-converge.yml"))
        self.assertNotIn("Select gway-001 executor from canonical inventory", role)
        self.assertNotIn("gway_remote_exec_run_user: \"{{ (lookup('file'", role)

    def test_only_preflight_selection_can_activate_guarded_identity(self):
        selection = SELECT.read_text()
        self.assertIn("include_tasks: node-exec-selected-prerequisites.yml", selection)
        select = role_source(SELECT.with_name("node-exec-selected-prerequisites.yml")) + selection
        self.assertIn("gway_remote_exec_run_user == gway_remote_resolved_executor_user", select)
        self.assertIn("verify-exec-cutover.py", select)
        self.assertIn("verify-exec-relay-policy.py", select)
        self.assertIn("Restore previous restricted relay sudoers", select)
        self.assertIn("Restore previous executor identity configuration", select)
        self.assertIn('mode: \'0700\'', select)
        self.assertIn('/var/lib/gway-remote-exec-{{ gway_remote_exec_run_user }}', select)

    def test_file_reader_exception_stays_pilot_only(self):
        select = SELECT.read_text()
        self.assertIn("{{ gway_remote_exec_run_user }} ALL=(gway-exec) NOPASSWD:", select)
        section = select.split("    - name: Permit only the isolated file reader as gway-exec", 1)[1]
        section = section.split("    - name:", 1)[0]
        self.assertIn("(ansible_hostname | default('')) == 'gway-001'", section)
        self.assertIn("gway_remote_exec_run_user != (gway_remote_exec_user | default('gway-exec'))", section)

    def test_no_appliance_watch_or_new_ssh_transport(self):
        role = role_source(MAIN)
        self.assertNotIn("- name: Enable periodic GWay Remote appliance watch", role)
        self.assertNotIn("- name: Install appliance watch systemd units", role)
        self.assertIn("node-exec-relay.yml", role)
        self.assertIn('deploy_helper can-skip "$revision"', DEPLOY.read_text())
        helper = (ROOT / "gway_remote/deploy_entrypoint.py").read_text()
        self.assertIn("and verify_node_worker_import()", helper)


if __name__ == "__main__":
    unittest.main()
