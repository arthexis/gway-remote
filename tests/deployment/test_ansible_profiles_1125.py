"""P3.1: the existing role and dedicated backend entrypoints stay isolated."""
from tests.support.integration_mode import ci_integration
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers.ansible_task_source import profile_binding, role_source, watchtower_source


ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/gway_remote/tasks"
MANAGED = "(ansible_hostname | default('')) is match('^gway-[0-9]+$')"
CONTROLLER = "(ansible_hostname | default('')) in gway_remote_controller_hosts"
MINIMAL = "not (gway_remote_minimal_bootstrap | default(false) | bool)"
RELAY = "gway_exec_transport_prepare | default(false) | bool"


class AnsibleProfilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The architecture/discovery job deliberately has no PyYAML.
        import yaml
        cls.yaml = yaml
        cls.tasks = yaml.safe_load(role_source(ROLE / "main.yml"))
        cls.by_name = {t["name"]: t for t in cls.tasks}

    def test_static_composition_preserves_preparation_activation_and_verification_order(self):
        main = self.yaml.safe_load((ROLE / "main.yml").read_text())
        self.assertEqual(
            [t["ansible.builtin.import_tasks"] for t in main[:-1]],
            ["receiver-preflight.yml", "core-prepare.yml", "core-package.yml",
             "controller-policy.yml", "provider-policy.yml", "receiver-activate.yml",
             "core-cli.yml", "core-verify.yml"],
        )
        self.assertTrue(all(set(t) == {"name", "ansible.builtin.import_tasks"} for t in main[:-1]))
        self.assertEqual(main[-1]["ansible.builtin.include_tasks"], "appliance-auxiliary.yml")
        self.assertEqual(main[-1]["when"], MINIMAL)
        self.assertEqual(len(self.tasks), len(self.by_name))
        order = list(self.by_name)
        required = [
            "Resolve node-local executor identity before provisioning",
            "Bind persistent executor selection for existing guarded installer",
            "Verify any existing restricted relay already matches the selected executor",
            "Verify runner user exists",
            "Install root-controlled executor concurrency policy",
            "Install canonical deployment policy inventory",
            "Prepare already selected executor before guarded package activation",
            "Install committed application package from one local archive",
            "Load gway-001 AgentOps repository policy from canonical inventory",
            "Stage explicitly approved MCP provider registrations",
            "Verify node-local executor identity without migration",
            "Provision private deployment state using selected executor identity",
            "Prepare restricted execution SSH bridge on enrolled nodes when opted in",
            "Install system-wide executable",
            "Verify read-only status JSON as runner user",
            "Assert packaged inspection target remains read-only",
            "Verify status schema",
            "Converge ordinary appliance auxiliary infrastructure",
        ]
        self.assertEqual(sorted(required, key=order.index), required)

    def test_receiver_and_controller_guards_are_kept_at_their_actual_tasks(self):
        for path in ROLE.glob("receiver-*.yml"):
            tasks = self.yaml.safe_load(path.read_text())
            self.assertTrue(tasks, path)
            for task in tasks:
                with self.subTest(path=path.name, task=task["name"]):
                    when = task["when"]
                    self.assertIn(MANAGED, [when] if isinstance(when, str) else when)
        controller = self.yaml.safe_load((ROLE / "controller-policy.yml").read_text())
        self.assertEqual(len(controller), 1)
        self.assertEqual(controller[0]["when"], CONTROLLER)
        self.assertEqual(self.by_name["Stage explicitly approved MCP provider registrations"]["when"],
                         "gway_mcp_sources is defined")
        self.assertEqual(self.by_name["Prepare restricted execution SSH bridge on enrolled nodes when opted in"]["when"],
                         [MANAGED, RELAY])
        package = self.by_name["Install committed application package from one local archive"]
        self.assertIn("['--guard-executor'] if " + MANAGED,
                      package["ansible.builtin.command"]["argv"])
        self.assertEqual(self.by_name["Converge ordinary appliance auxiliary infrastructure"]["when"], MINIMAL)

    def test_dedicated_backend_playbooks_are_not_appliance_role_compositions(self):
        for rel in ("playbooks/gway001-mcp-runtime.yml", "playbooks/watchtower-mcp.yml", "abb-relay.yml"):
            with self.subTest(playbook=rel):
                path = ROOT / "ansible" / rel
                text = path.read_text()
                play = self.yaml.safe_load(text)[0]
                self.assertEqual(play["hosts"], "localhost")
                self.assertEqual(play["connection"], "local")
                self.assertNotIn("roles", play)
                self.assertNotIn("appliance-auxiliary.yml", text)
                self.assertNotIn("tasks/main.yml", text)
                self.assertNotIn("controller-policy.yml", text)
                self.assertNotIn("core-cli.yml", text)
        abb = self.yaml.safe_load((ROOT / "ansible/abb-relay.yml").read_text())[0]
        self.assertIn("ansible_hostname == 'ocpp-abb-1'", abb["tasks"][0]["ansible.builtin.assert"]["that"])
        self.assertIn("gway_abb_relay_authorize | default(false) | bool", abb["tasks"][0]["ansible.builtin.assert"]["that"])
        watchtower = self.yaml.safe_load(watchtower_source(ROOT / "ansible/playbooks/watchtower-mcp.yml"))[0]
        names = [t["name"] for t in watchtower["tasks"]]
        self.assertLess(names.index("Refuse first-time deployment or unexpected paths"),
                        names.index("Stage and activate only the dedicated MCP runtime"))
        runtime = next(t for t in watchtower["tasks"] if t["name"] == "Stage and activate only the dedicated MCP runtime")
        self.assertIn("rescue", runtime)
        self.assertIn("Verify gateway is reachable only on its existing loopback listener",
                      [t["name"] for t in runtime["block"]])
        controller = self.yaml.safe_load((ROOT / "ansible/playbooks/gway001-mcp-runtime.yml").read_text())[0]
        self.assertIn("lookup('pipe', 'hostname -s') == 'gway-001'",
                      controller["tasks"][0]["ansible.builtin.assert"]["that"])

    def test_inventory_retains_exact_appliance_admission_boundaries(self):
        groups = self.yaml.safe_load((ROOT / "ansible/inventory/deployment.yml").read_text())["all"]["children"]
        self.assertEqual(set(groups["controller"]["hosts"]), {"gway-001"})
        self.assertEqual(set(groups["quality"]["hosts"]), {"gway-004"})
        hosts = {host: policy for group in groups.values() for host, policy in group["hosts"].items()}
        self.assertTrue({"gway-003", "gway-006"}.isdisjoint(hosts))
        self.assertEqual({h for h, policy in hosts.items() if policy.get("remote_inspection_allowed")},
                         {"gway-004"})
        self.assertEqual({h for h, policy in hosts.items() if policy.get("gway_agent_allowed_repos")},
                         {"gway-001"})
        for name in ("gway-002", "gway-004", "gway-005", "ocpp-abb-1"):
            self.assertEqual(hosts[name]["remote_managed_repositories"], [])
        self.assertEqual(hosts["ocpp-abb-1"]["abb_deployment_repositories"], ["arthexis", "ocpp-reports"])
        self.assertEqual(self.by_name["Verify packaged inspection inventory"]["ansible.builtin.command"]["argv"][-1],
                         "{{ gway_remote_inspection_hosts | first }}")

    def test_watchtower_keeps_independent_probes_and_compensation(self):
        def tasks(name):
            path = ROOT / f"ansible/playbooks/watchtower-{name}.yml"
            return self.yaml.safe_load(watchtower_source(path))[0]["tasks"]

        mcp = tasks("mcp")
        runtime, finish, observation = mcp[-3:]
        for section in ("block", "rescue"):
            probes = [t["ansible.builtin.uri"] for t in runtime[section] if "ansible.builtin.uri" in t]
            self.assertEqual([p["status_code"] for p in probes], [405, 200])
            self.assertTrue(all(p["follow_redirects"] == "none" and not p["use_proxy"] for p in probes))
        self.assertIn("--verified", finish["ansible.builtin.command"]["argv"])
        self.assertEqual(finish["register"], "mcp_finish_result")
        self.assertEqual(set(observation), {"name", "ansible.builtin.debug", "vars", "when"})
        self.assertEqual(observation["ansible.builtin.debug"]["msg"],
                         "gway_mcp_compatible {{ mcp_attempt }} {{ mcp_sha.stdout }}")
        self.assertIn("mcp_supervised | default(false) | bool", observation["when"])
        self.assertIn("mcp_finish_result.stdout", observation["when"][-1])
        self.assertIn("mcp_original_target.stdout", observation["when"][-1])
        classification = next(t["ansible.builtin.set_fact"]["mcp_rollback_result"]
                              for t in runtime["rescue"] if "ansible.builtin.set_fact" in t)
        for gate in ("mcp_rollback_gateway_check", "mcp_rollback_oauth_check", "issuer", "S256"):
            self.assertIn(gate, classification)
        feed, pdf = (tasks(name)[-1] for name in ("mobile-feed-route", "odoo-pdf-route"))
        self.assertEqual(feed["rescue"][:-1], pdf["rescue"][:-1])
        for route in (feed, pdf):
            self.assertFalse(route["block"][0]["ansible.builtin.blockinfile"]["create"])
            self.assertEqual(route["block"][2]["when"], "watchtower_route_change.changed")
            self.assertIn("ansible.builtin.fail", route["rescue"][-1])
        self.assertEqual([t["ansible.builtin.uri"]["status_code"] for t in feed["block"][3:]], [401, 401])

    @ci_integration
    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible unavailable")
    def test_watchtower_imports_parse_without_executing_remote_tasks(self):
        for name in ("mcp", "mobile-feed-route", "odoo-pdf-route"):
            path = ROOT / f"ansible/playbooks/watchtower-{name}.yml"
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(path), "--list-tasks"],
                                    capture_output=True, text=True, cwd=ROOT, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Resolve reviewed repository commit" if name == "mcp" else
                          "Read existing GWay Remote snippet for exact rollback", result.stdout)

    @ci_integration
    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible unavailable")
    def test_inventory_cannot_silently_reassign_controller_or_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "inventory/deployment.yml"
            inventory.parent.mkdir()
            path = Path(directory) / "probe.yml"
            path.write_text(self.yaml.safe_dump([dict(hosts="localhost", connection="local",
                                                      gather_facts=False, tasks=profile_binding(ROLE))]))
            for group, host in (("controller", "gway-002"), ("quality", "gway-005")):
                policy = self.yaml.safe_load((ROOT / "ansible/inventory/deployment.yml").read_text())
                policy["all"]["children"][group]["hosts"][host] = {}
                inventory.write_text(self.yaml.safe_dump(policy))
                result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(path)],
                                        capture_output=True, text=True, cwd=directory, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Unexpected controller or inspection membership", result.stdout)

    @ci_integration
    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible unavailable")
    def test_real_ansible_static_imports_preserve_task_order_without_activation(self):
        result = subprocess.run(
            ["ansible-playbook", "-i", "gway_remote,", str(ROOT / "ansible/playbook.yml"),
             "--list-tasks"],
            capture_output=True, text=True, cwd=ROOT, timeout=30,
            env={**os.environ, "ANSIBLE_NOCOLOR": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        positions = [result.stdout.index(t["name"]) for t in self.tasks if "block" not in t]
        self.assertEqual(positions, sorted(positions))

    @ci_integration
    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible unavailable")
    def test_profile_guards_with_real_ansible_on_disposable_debug_tasks(self):
        # Use the guards taken from the reviewed task graph, never the effects.
        # The fixture only reads inventory and evaluates local guards; there is no become,
        # fact gathering, package installation, service or network operation.
        probes = {
            "core": "Verify runner user exists",
            "receiver": "Verify node-local executor identity without migration",
            "controller": "Load gway-001 AgentOps repository policy from canonical inventory",
            "provider": "Stage explicitly approved MCP provider registrations",
            "relay": "Prepare restricted execution SSH bridge on enrolled nodes when opted in",
            "aux": "Converge ordinary appliance auxiliary infrastructure",
        }
        matrix = {
            "controller": ({"ansible_hostname": "gway-001"}, {"core", "receiver", "controller", "aux"}),
            "receiver": ({"ansible_hostname": "gway-002"}, {"core", "receiver", "aux"}),
            "minimal": ({"ansible_hostname": "gway-003", "gway_remote_minimal_bootstrap": True,
                         "gway_exec_transport_prepare": True}, {"core", "receiver", "relay"}),
            "quality": ({"ansible_hostname": "gway-004"}, {"core", "receiver", "aux"}),
            "unlisted": ({"ansible_hostname": "gway-006"}, {"core", "receiver", "aux"}),
            "generic": ({"ansible_hostname": "devbox", "gway_remote_minimal_bootstrap": True},
                        {"core"}),
            "explicit_provider": ({"ansible_hostname": "gway-005", "gway_remote_minimal_bootstrap": True,
                                   "gway_mcp_sources": []}, {"core", "receiver", "provider"}),
            "abb": ({"ansible_hostname": "ocpp-abb-1", "gway_remote_minimal_bootstrap": True,
                     "gway_exec_transport_prepare": True}, {"core"}),
            "watchtower": ({"ansible_hostname": "watchtower", "gway_remote_minimal_bootstrap": True,
                            "gway_exec_transport_prepare": True}, {"core"}),
        }
        plays = []
        expected = set()
        for case, (variables, selected) in matrix.items():
            # Run only the real read-only inventory binding and assertions.
            tasks = profile_binding(ROLE)
            for label, name in probes.items():
                marker = f"P31:{case}:{label}"
                task = {"name": "Evaluate profile guard", "ansible.builtin.debug": {"msg": marker}}
                if "when" in self.by_name[name]:
                    task["when"] = self.by_name[name]["when"]
                tasks.append(task)
                if label in selected:
                    expected.add(marker)
            plays.append({"hosts": "localhost", "connection": "local", "gather_facts": False,
                          "become": False, "vars": variables, "tasks": tasks})
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "inventory"
            inventory.mkdir()
            shutil.copyfile(ROOT / "ansible/inventory/deployment.yml", inventory / "deployment.yml")
            path = Path(directory) / "profile-probe.yml"
            path.write_text(self.yaml.safe_dump(plays))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(path)],
                capture_output=True, text=True, cwd=directory, timeout=45,
                env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default",
                     "ANSIBLE_LOCAL_TEMP": directory},
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = set(re.findall(r'"msg": "(P31:[a-z_]+:[a-z]+)"', result.stdout))
        self.assertEqual(observed, expected)


if __name__ == "__main__":
    unittest.main()
