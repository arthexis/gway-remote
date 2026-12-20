"""Ansible B2a installation gate: no live executor or implied activation."""
from pathlib import Path
import unittest
from tests.helpers.ansible_task_source import role_source

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "ansible/roles/gway_remote/defaults/main.yml"
MAIN = ROOT / "ansible/roles/gway_remote/tasks/main.yml"
PREPARE = ROOT / "ansible/roles/gway_remote/tasks/node-exec-prepare.yml"
WORKER = ROOT / "gway_remote/node_exec_worker.py"


class ExecutorPreparationTests(unittest.TestCase):
    def test_managed_node_converges_without_user_flags(self):
        defaults = DEFAULTS.read_text()
        main = role_source(MAIN)
        self.assertNotIn("exec_prepare:", defaults)
        self.assertNotIn("exec_enable:", defaults)
        self.assertIn("node-exec-prepare.yml", main)
        gate = "when: (ansible_hostname | default('')) is match('^gway-[0-9]+$')"
        self.assertIn(gate, main)
        import re
        pattern = r"^gway-[0-9]+$"
        for host in ("gway-001", "gway-002", "gway-005"):
            self.assertIsNotNone(re.fullmatch(pattern, host))
        for host in ("", "watchtower", "ip-172-26-10-176", "gway-001-extra"):
            self.assertIsNone(re.fullmatch(pattern, host))

    def test_account_locked_unprivileged_with_private_storage(self):
        task = PREPARE.read_text()
        for text in ("ansible.builtin.user:", "password_lock: true",
                     "shell: /usr/sbin/nologin", "create_home: false",
                     'groups: ""', "append: false", 'mode: "0700"',
                     "gway_remote_exec_groups.stdout.split() == [gway_remote_exec_user]",
                     "gway_remote_exec_user != 'root'"):
            with self.subTest(value=text):
                self.assertIn(text, task)

    def test_no_implicit_linger_or_network_activation(self):
        task = PREPARE.read_text()
        self.assertNotIn("when: exec_enable", task)
        self.assertIn("loginctl, enable-linger", task)
        self.assertNotIn("ansible.builtin.systemd:", task)
        self.assertNotIn("authorized_key", task)
        self.assertNotIn("sudoers.d", task)
        self.assertNotIn("gway:execute", task)

    def test_standalone_bootstrap_prepares_dormant_account(self):
        bootstrap = (ROOT / "gway_remote/wireguard_satellite.py").read_text()
        self.assertIn("def prepare_dormant_executor(", bootstrap)
        self.assertIn("result.update(prepare_dormant_executor())", bootstrap)
        self.assertIn('"execution_enabled": False', bootstrap)
        self.assertIn('"loginctl", "enable-linger"', bootstrap)
        self.assertIn("if not args.repair_host_identity:", bootstrap)

    def test_worker_imports_from_root_owned_install_tree(self):
        worker = WORKER.read_text()
        self.assertNotIn("--setenv=PYTHONPATH=/opt/gway-remote", worker)
        self.assertIn('python, "-I", "-B", "-c", bootstrap, str(PACKAGE_DIRECTORY.parent)', worker)
        self.assertIn("runpy.run_module('gway_remote.node_exec_worker'", worker)
        # The default account retains its established directory, while the
        # explicitly configured operator uses separate private job storage.
        self.assertIn('"--working-directory=" +', worker)
        self.assertIn('"/var/lib/gway-exec" if selected_user() == DEFAULT_USER', worker)
        self.assertIn('str(self.path.parent)', worker)
        self.assertIn('"/bin/sh", "-c", row["command"]', worker)


if __name__ == "__main__":
    unittest.main()
