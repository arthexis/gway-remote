"""Staged satellite composition: no live nodes or owner installers in CI."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "ansible/inventory/satellite-staging.yml"
PLAYBOOK = ROOT / "ansible/playbooks/provision-satellite.yml"


class SatelliteProfileTests(unittest.TestCase):
    def test_inventory_is_isolated_and_deny_by_default(self):
        group = json.loads(INVENTORY.read_text())["all"]["children"]["satellite_staging"]
        self.assertEqual(list(group["hosts"]), ["gway-003"])
        self.assertEqual(group["vars"]["ansible_connection"], "local")
        profile = group["vars"]["satellite_profile"]
        self.assertEqual(profile["collector_node"], "ocpp-abb-1")
        self.assertEqual(profile["reports_role"], "satellite")
        self.assertFalse(profile["agentops"])
        self.assertEqual(profile["remote_managed_repositories"], [])
        self.assertFalse(profile["discover_dhcp"])
        self.assertFalse(profile["discover_wired_auto"])
        self.assertEqual(
            [item["repository"] for item in profile["components"]],
            ["arthexis/ocpp-csms", "arthexis/ocpp-reports"],
        )
        for item in profile["components"]:
            self.assertRegex(item["revision"], r"^[a-f0-9]{40}$")

    def test_no_authority_or_private_site_data_in_inventory(self):
        profile = INVENTORY.read_text().lower()
        for forbidden in ("password", "token", "secret", "private_key", "ansible_host"):
            self.assertNotIn(forbidden, profile)


@unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible runtime not installed")
class SatellitePlanTests(unittest.TestCase):
    def run_play(self, *args):
        return subprocess.run(
            ["ansible-playbook", "-i", str(INVENTORY), str(PLAYBOOK), *args],
            cwd=ROOT, capture_output=True, text=True, timeout=90,
        )

    def test_syntax_and_default_read_only_plan(self):
        syntax = self.run_play("--syntax-check")
        self.assertEqual(syntax.returncode, 0, syntax.stdout + syntax.stderr)
        for args in ((), ("--check", "-e", "satellite_action=apply")):
            with self.subTest(args=args):
                plan = self.run_play(*args)
                self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
                self.assertIn("separate_operator_bootstrap", plan.stdout)
                self.assertIn("separate_console_trial", plan.stdout)
                self.assertIn("separate_private_provisioning", plan.stdout)
                self.assertRegex(plan.stdout, r"changed=0\s")
                self.assertNotRegex(plan.stdout, r"changed: \[gway-003\]")

    def test_unapproved_apply_fails_before_installers(self):
        result = self.run_play("-e", "satellite_action=apply")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Require matching fresh-node identity", result.stdout)
        self.assertNotIn("Converge GWay Remote", result.stdout)

    def test_component_source_validation_is_concise_and_fails_closed(self):
        # Execute the actual preflight task, never the owner installers.
        import yaml
        tasks = yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]
        apply = next(task for task in tasks if task["name"].startswith("Apply only"))
        gate = next(task for task in apply["block"]
                    if task["name"] == "Verify clean component revisions")
        self.assertNotIn("register", gate)
        self.assertEqual(gate["loop_control"]["label"], "{{ item.name }}")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source"
            source.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()
            git("init", "-q")
            (source / "tracked").write_text("clean")
            git("add", "tracked")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "fixture")
            revision = git("rev-parse", "HEAD")
            play = Path(folder) / "preflight.json"
            variables = {
                "satellite_remote_checkout": str(source),
                "satellite_remote_revision": revision,
                "satellite_csms_checkout": str(source),
                "satellite_reports_checkout": str(source),
                "satellite_profile": {"components": [{"revision": revision}, {"revision": revision}]},
            }
            def run_gate():
                play.write_text(json.dumps([{"hosts": "localhost", "connection": "local",
                                            "gather_facts": False, "vars": variables,
                                            "tasks": [gate]}]))
                return subprocess.run(["ansible-playbook", "-i", "localhost,", str(play)],
                                      capture_output=True, text=True, timeout=45)

            clean = run_gate()
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            for name in ("gway-remote", "ocpp-csms", "ocpp-reports"):
                self.assertIn("(item=" + name + ")", clean.stdout)
            self.assertNotIn('"invocation"', clean.stdout)
            self.assertRegex(clean.stdout, r"changed=0\s")
            variables["satellite_remote_revision"] = "0" * 40
            wrong = run_gate()
            self.assertNotEqual(wrong.returncode, 0)
            self.assertIn("Revision mismatch", wrong.stdout + wrong.stderr)
            variables["satellite_remote_revision"] = revision
            for name in ("untracked", "tracked"):
                (source / name).write_text("dirty")
                dirty = run_gate()
                self.assertNotEqual(dirty.returncode, 0)
                self.assertIn("Component checkout is dirty", dirty.stdout + dirty.stderr)
                if name == "untracked":
                    (source / name).unlink()

    def test_unsupported_action_fails(self):
        result = self.run_play("-e", "satellite_action=register")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Validate isolated profile", result.stdout)


if __name__ == "__main__":
    unittest.main()
