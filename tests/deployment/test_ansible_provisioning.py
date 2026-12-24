import unittest
from tests.helpers.ansible_task_source import role_source
from pathlib import Path


class ProvisioningTests(unittest.TestCase):
    def test_role_only_installs_cli_and_checks_status(self):
        tasks = role_source(Path("ansible/roles/gway_remote/tasks/main.yml"))
        self.assertIn("install-cli.sh", tasks)
        status = tasks.split("- name: Verify read-only status JSON as runner user", 1)[1].split("\n- name:", 1)[0]
        self.assertIn("- /usr/local/bin/gway-remote", status)
        self.assertIn("- status", status)
        self.assertIn("- --json", status)
        self.assertIn("- /usr/bin/sudo", status)
        self.assertIn("/etc/gway-remote/deployment.yml", tasks)
        self.assertIn('src: "{{ playbook_dir }}/inventory/deployment.yml"', tasks)
        self.assertNotIn('src: "{{ playbook_dir }}/../inventory/deployment.yml"', tasks)
        self.assertIn("gway-004", tasks)
        self.assertIn("remote_inspection_allowed", tasks)
        self.assertIn("changed_when: false", tasks)
        self.assertNotIn("deploy-batch", tasks)
        self.assertNotIn("systemctl", tasks)

    def test_runtime_policy_is_not_bundled_below_zipapp_path(self):
        policy = Path("gway_remote/deployment_policy.py").read_text()
        self.assertIn('Path("/etc/gway-remote/deployment.yml")', policy)
        self.assertNotIn('parents[1] / "ansible"', policy)

    def test_seed_installer_is_shipped_but_not_executed(self):
        """Deployment must deliver the reviewed script without applying it."""
        source = role_source(Path("ansible/roles/gway_remote/tasks/main.yml"))
        heading = "- name: Install opt-in Agent Ops seed workspace configurator"
        self.assertEqual(source.count(heading), 1)
        section = source.split(heading, 1)[1].split("\n- name:", 1)[0]
        self.assertIn("ansible.builtin.copy:", section)
        self.assertIn("scripts/configure-agent-seed-workspace.sh", section)
        self.assertIn('mode: "0755"', section)
        self.assertIn("owner: root", section)
        self.assertIn("group: root", section)
        self.assertTrue(Path("scripts/configure-agent-seed-workspace.sh").is_file())
        self.assertNotIn("cmd: sh {{ gway_remote_install_root }}/scripts/configure-agent-seed-workspace.sh", source)

    def test_agentops_policy_has_real_newline_not_literal_escape(self):
        source = role_source(Path("ansible/roles/gway_remote/tasks/main.yml"))
        section = source.split("- name: Install AgentOps repository policy", 1)[1].split("\n- name:", 1)[0]
        self.assertIn("content: |", section)
        self.assertIn("gway_agent_allowed_repos | join", section)
        self.assertNotIn(r"\\n", section)

    def test_local_deploy_wrapper(self):
        script = Path('deploy.sh').read_text()
        self.assertIn('ansible-playbook', script)
        self.assertIn("-i 'gway_remote,' -c local", script)

    def test_playbook_requires_explicit_inventory(self):
        playbook = Path("ansible/playbook.yml").read_text()
        self.assertIn("hosts: gway_remote", playbook)
        self.assertIn("gway_remote", playbook)

    def test_sound_helper_is_provisioned_root_owned(self):
        tasks = role_source(Path("ansible/roles/gway_remote/tasks/appliance-auxiliary.yml"))
        self.assertIn("scripts/gway-promote-sound", tasks)
        self.assertIn("dest: /usr/local/sbin/gway-promote-sound", tasks)
        self.assertIn("validate: \"/usr/sbin/visudo -cf %s\"", tasks)
        self.assertIn("gway_remote_runner_user", tasks)
        self.assertIn('mode: "0440"', tasks)
        import yaml
        import shlex
        task = next(t for t in yaml.safe_load(tasks)
                    if t.get("name") == "Install fixed-purpose public sound helper")
        copy = task["ansible.builtin.copy"]
        self.assertEqual(copy["dest"], "/usr/local/sbin/gway-promote-sound")
        self.assertEqual((copy["owner"], copy["group"], copy["mode"]),
                         ("root", "root", "0755"))
        argv = shlex.split(copy["validate"])
        self.assertEqual(argv[:2], ["/usr/bin/python3", "-c"])
        self.assertIn("ast.parse", argv[2])
        self.assertEqual(argv[-1], "%s")

    def test_remote_only_skips_auxiliary_tasks_not_core_executor(self):
        import yaml
        tasks = yaml.safe_load(role_source(Path("ansible/roles/gway_remote/tasks/main.yml")))
        guarded = next(t for t in tasks if t.get("ansible.builtin.include_tasks") == "appliance-auxiliary.yml")
        self.assertEqual(guarded["when"], "not (gway_remote_minimal_bootstrap | default(false) | bool)")
        core = [t.get("ansible.builtin.include_tasks") for t in tasks if t is not guarded]
        self.assertIn("node-exec-converge.yml", core)
        self.assertNotIn("node-exec-select.yml", core)
        self.assertIn("node-exec-relay.yml", core)
        self.assertIn("node-mcp-deploy.yml", core)


if __name__ == "__main__":
    unittest.main()
