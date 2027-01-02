"""P3.3: fixed auxiliary recipes preserve capability and approval gates."""
from tests.support.integration_mode import ci_integration
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers.ansible_task_source import profile_binding, role_source

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/gway_remote/tasks"
CONTROLLER = "(ansible_hostname | default('')) in gway_remote_controller_hosts"
NOT_MINIMAL = "not (gway_remote_minimal_bootstrap | default(false) | bool)"
VENDOR_PRESENT = "exec_wayvnc_controller.stat.exists | default(false)"


class AuxiliaryProfilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import yaml
        cls.load = staticmethod(lambda path: yaml.safe_load(path.read_text()))

    def test_auxiliary_dispatch_remains_inside_full_profile(self):
        main = self.load(ROLE / "main.yml")
        self.assertEqual(main[-1]["ansible.builtin.include_tasks"], "appliance-auxiliary.yml")
        self.assertEqual(main[-1]["when"], NOT_MINIMAL)
        aux = self.load(ROLE / "appliance-auxiliary.yml")
        self.assertEqual([task["ansible.builtin.import_tasks"] for task in aux], [
            "auxiliary-sound.yml", "auxiliary-github-health.yml",
            "auxiliary-runner-watchdog.yml", "auxiliary-webos.yml",
            "auxiliary-manual-deploy.yml",
        ])
        self.assertTrue(all(set(task) == {"name", "ansible.builtin.import_tasks"} for task in aux))
        for path in ("playbooks/gway001-mcp-runtime.yml", "playbooks/watchtower-mcp.yml", "abb-relay.yml"):
            self.assertNotIn("appliance-auxiliary.yml", (ROOT / "ansible" / path).read_text())

    def test_sound_helper_retains_only_existing_local_runner_grant(self):
        sound = self.load(ROLE / "auxiliary-sound.yml")
        self.assertEqual(len(sound), 2)
        grant = sound[1]["ansible.builtin.copy"]
        self.assertEqual(grant["dest"], "/etc/sudoers.d/gway-remote-public-sound")
        self.assertEqual(grant["content"].strip(),
                         "{{ gway_remote_runner_user }} ALL=(root) NOPASSWD: /usr/local/sbin/gway-promote-sound *")
        self.assertEqual(grant["mode"], "0440")

    def test_health_activation_requires_private_token_and_watchdog_preflight(self):
        health = {t["name"]: t for t in self.load(ROLE / "auxiliary-github-health.yml")}
        enable = health["Enable GitHub Health timer only when private token configuration exists"]
        stop = health["Keep GitHub Health timer disabled until private token is provisioned"]
        token = health["Validate private GitHub Health credentials"]
        self.assertEqual(enable["when"], "github_health_token_config.stat.exists")
        self.assertEqual(stop["when"], "not github_health_token_config.stat.exists")
        self.assertIn("github_health_token_config.stat.mode == '0600'", token["ansible.builtin.assert"]["that"])
        watchdog, = self.load(ROLE / "auxiliary-runner-watchdog.yml")
        self.assertEqual(watchdog["when"], CONTROLLER)
        preflight = watchdog["block"][-2]
        self.assertEqual(preflight["when"], "github_health_token_config.stat.exists")
        activation = watchdog["block"][-1]["ansible.builtin.systemd"]
        self.assertIn("runner_watchdog_preflight.rc | default(1)", activation["enabled"])
        self.assertIn("runner_watchdog_preflight.rc | default(1)", activation["state"])

    def test_webos_is_001_only_and_never_enables_timer(self):
        webos = self.load(ROLE / "auxiliary-webos.yml")
        for task in webos:
            guards = task["when"] if isinstance(task["when"], list) else [task["when"]]
            self.assertIn(CONTROLLER, guards)
        retired = webos[-1]["block"]
        disable = next(t["ansible.builtin.systemd"] for t in retired
                       if t["name"] == "Disable the legacy gway-001 webOS retry timer")
        self.assertEqual(disable["state"], "stopped")
        self.assertIs(disable["enabled"], False)

    def test_manual_deployment_retirement_is_001_only_and_never_enables_timer(self):
        retire = self.load(ROLE / "auxiliary-manual-deploy.yml")
        guard = "(ansible_hostname | default('')) == 'gway-001'"
        self.assertEqual(retire[0]["when"], guard)
        self.assertIn(guard, retire[1]["when"])
        block = retire[1]["block"]
        disable = next(t["ansible.builtin.systemd"] for t in block
                       if t["name"] == "Disable and stop only the legacy deployment timer")
        self.assertEqual(disable, {"name": "gway-remote-watch.timer", "state": "stopped", "enabled": False})
        remove = next(t["ansible.builtin.file"] for t in block if t["name"].startswith("Remove retired timer"))
        self.assertEqual(remove, {"path": "/etc/systemd/system/gway-remote-watch.timer", "state": "absent"})

    def test_wayvnc_activation_keeps_capability_gate_and_shared_runtime_fence(self):
        selected = self.load(ROLE / "node-exec-selected-prerequisites.yml")
        names = [t["name"] for t in selected]
        import_task = selected[names.index("Converge existing WayVNC controller integration")]
        self.assertEqual(import_task["ansible.builtin.import_tasks"], "wayvnc-integration.yml")
        self.assertLess(names.index(import_task["name"]), names.index("Refuse remaining unsafe runtime permissions"))
        wayvnc = {t["name"]: t for t in self.load(ROLE / "wayvnc-integration.yml")}
        self.assertEqual(wayvnc["Install managed WayVNC launcher"]["when"], VENDOR_PRESENT)
        restart = wayvnc["Restart WayVNC controller or recover pending activation"]["when"]
        self.assertIn(VENDOR_PRESENT, restart)
        self.assertIn("exec_wayvnc_activation_required | bool", restart)
        self.assertEqual(wayvnc["Remove managed WayVNC override when vendor controller is absent"]["when"],
                         f"not ({VENDOR_PRESENT})")

    def test_agentops_rejects_noncontroller_before_policy_and_preserves_independent_providers(self):
        policy = self.load(ROLE / "provider-policy.yml")
        self.assertIn(CONTROLLER, policy[0]["ansible.builtin.assert"]["that"])
        self.assertEqual(policy[1]["ansible.builtin.import_tasks"], "controller-agentops-policy.yml")
        self.assertEqual(policy[2]["ansible.builtin.include_tasks"], "mcp-source-provision.yml")
        self.assertEqual(policy[2]["when"], "gway_mcp_sources is defined")
        source = role_source(ROLE / "main.yml")
        self.assertLess(source.index(policy[0]["name"]), source.index("Install AgentOps repository policy"))

    @ci_integration
    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible unavailable")
    def test_actual_component_guards_with_disposable_debug_tasks(self):
        import yaml
        outer = self.load(ROLE / "main.yml")[-1]["when"]
        health = {t["name"]: t for t in self.load(ROLE / "auxiliary-github-health.yml")}
        controller = self.load(ROLE / "auxiliary-runner-watchdog.yml")[0]["when"]
        webos = self.load(ROLE / "auxiliary-webos.yml")[0]["when"]
        wayvnc = {t["name"]: t for t in self.load(ROLE / "wayvnc-integration.yml")}
        provider = self.load(ROLE / "provider-policy.yml")[-1]["when"]
        probes = {
            "sound": [outer],
            "healthstart": [outer, health["Enable GitHub Health timer only when private token configuration exists"]["when"]],
            "healthstop": [outer, health["Keep GitHub Health timer disabled until private token is provisioned"]["when"]],
            "watchdog": [outer, controller],
            "webos": [outer, webos],
            "wayvnc": [wayvnc["Install managed WayVNC launcher"]["when"]],
            "provider": [provider],
        }
        cases = {
            "controller": ("gway-001", False, True, True, True,
                           {"sound", "healthstart", "watchdog", "webos", "wayvnc", "provider"}),
            "receiver": ("gway-002", False, False, False, False, {"sound", "healthstop"}),
            "minimal": ("gway-003", True, True, True, False, {"wayvnc"}),
            "explicit": ("gway-005", True, False, False, True, {"provider"}),
        }
        plays, expected = [], set()
        for case, (hostname, minimal, token, vendor, optin, enabled) in cases.items():
            variables = {
                "ansible_hostname": hostname, "gway_remote_minimal_bootstrap": minimal,
                "github_health_token_config": {"stat": {"exists": token}},
                "exec_wayvnc_controller": {"stat": {"exists": vendor}},
            }
            if optin:
                variables["gway_mcp_sources"] = []
            tasks = profile_binding(ROLE)
            for label, guards in probes.items():
                marker = f"P33:{case}:{label}"
                tasks.append({"name": "Probe component guard", "ansible.builtin.debug": {"msg": marker},
                              "when": guards})
                if label in enabled:
                    expected.add(marker)
            plays.append({"hosts": "localhost", "connection": "local", "gather_facts": False,
                          "become": False, "vars": variables, "tasks": tasks})
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "inventory"
            inventory.mkdir()
            shutil.copyfile(ROOT / "ansible/inventory/deployment.yml", inventory / "deployment.yml")
            path = Path(directory) / "guards.yml"
            path.write_text(yaml.safe_dump(plays))
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(path)],
                capture_output=True, text=True, timeout=45, cwd=directory,
                env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default",
                     "ANSIBLE_LOCAL_TEMP": directory},
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = set(re.findall(r'"msg": "(P33:[a-z]+:[a-z]+)"', result.stdout))
        self.assertEqual(observed, expected)


if __name__ == "__main__":
    unittest.main()
