"""Staged satellite composition: no live nodes or owner installers in CI."""
from tests.support.integration_mode import ci_integration
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "ansible/inventory/satellite-staging.yml"
PLAYBOOK = ROOT / "ansible/playbooks/provision-satellite.yml"


class SatelliteProfileTests(unittest.TestCase):
    def test_inventory_is_isolated_and_deny_by_default(self):
        group = json.loads(INVENTORY.read_text())["all"]["children"]["satellite_staging"]
        self.assertEqual(list(group["hosts"]), ["gway-003", "gway-006"])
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
            ["ansible-playbook", "-i", str(INVENTORY), str(PLAYBOOK), "--limit", "gway-003", *args],
            cwd=ROOT, capture_output=True, text=True, timeout=90,
        )

    @ci_integration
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

    @ci_integration
    def test_unapproved_apply_fails_before_installers(self):
        old_apply = self.run_play("-e", "satellite_action=apply")
        self.assertNotEqual(old_apply.returncode, 0, old_apply.stdout + old_apply.stderr)
        self.assertIn("scripts/provision-satellite.sh --apply", old_apply.stdout)
        result = self.run_play("-e", "satellite_action=preflight")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Require matching fresh-node identity", result.stdout)
        self.assertNotIn("Verify clean component revisions", result.stdout)

    @ci_integration
    def test_component_source_validation_is_concise_and_fails_closed(self):
        # Execute the actual preflight task, never the owner installers.
        # Use Ansible's own interpreter: system Ansible can be installed
        # separately from the project's Python test environment.
        interpreter = Path(shutil.which("ansible-playbook")).read_text().splitlines()[0]
        self.assertTrue(interpreter.startswith("#!"))
        import shlex
        argv = shlex.split(interpreter[2:])
        parser = "import yaml,json,sys; print(json.dumps(yaml.safe_load(open(sys.argv[1]))))"
        tasks = json.loads(subprocess.check_output([*argv, "-c", parser, str(PLAYBOOK)], text=True))[0]["tasks"]
        apply = next(task for task in tasks if task["name"].startswith("Preflight only"))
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

    @ci_integration
    def test_unsupported_action_fails(self):
        result = self.run_play("-e", "satellite_action=register")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Validate isolated profile", result.stdout)


class SatelliteStreamingTests(unittest.TestCase):
    """Exercise the actual shell composition using harmless owner fixtures."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote = self.root / "remote"
        self.csms = self.root / "CSMS checkout"
        self.reports = self.root / "Reports checkout"
        self.bin = self.root / "bin"
        for directory in (self.remote / "scripts", self.csms, self.reports, self.bin):
            directory.mkdir(parents=True)
        self.script = self.remote / "scripts/provision-satellite.sh"
        shutil.copyfile(ROOT / "scripts/provision-satellite.sh", self.script)
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ["PATH"],
                        RELEASE=str(self.root / "release"), FIXTURE_STAGE="")
        self.write(self.bin / "hostname", "#!/bin/sh\necho gway-003\n")
        self.write(self.bin / "ansible-playbook", '''#!/bin/sh
printf 'preflight %s\\n' "$*"
[ "$FIXTURE_STAGE" != preflight ] || exit 3
''')
        self.write(self.remote / "deploy.sh", '''#!/bin/sh
set -eu
[ "$GWAY_REMOTE_SKIP_MCP" = 1 ]
echo 'remote task'
''')
        self.write(self.csms / "deploy.sh", '''#!/bin/sh
set -eu
printf 'CSMS task %s\\n' "$*"
[ "$FIXTURE_STAGE" != csms ] || exit 4
if [ "$FIXTURE_STAGE" = stream ]; then
    n=0
    while [ ! -f "$RELEASE" ]; do
        n=$((n + 1))
        [ "$n" -lt 200 ] || exit 5
        sleep .1
    done
fi
echo 'CSMS finished'
''')
        self.write(self.reports / "deploy.sh", '''#!/bin/sh
set -eu
[ "$OCPP_REPORTS_NGINX_ENABLED" = false ]
[ "$OCPP_REPORTS_DIAGNOSTICS_NGINX_ENABLED" = false ]
[ "$OCPP_REPORTS_LOCAL_INGEST_ENABLED" = false ]
[ "$1" = --satellite ]
echo 'reports task'
''')
        self.write(self.bin / "systemctl", '''#!/bin/sh
printf 'service %s\\n' "$*"
''')
        self.command = ["sh", str(self.script), "--apply", "a" * 40,
                        str(self.csms), str(self.reports)]

    def write(self, path, source):
        path.write_text(source)
        path.chmod(0o755)

    def test_owner_output_visible_before_installer_exits(self):
        self.env["FIXTURE_STAGE"] = "stream"
        log = self.root / "console.log"
        with log.open("wb") as out:
            proc = subprocess.Popen(self.command, env=self.env, stdout=out,
                                    stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and proc.poll() is None:
                    if "CSMS task" in log.read_text():
                        break
                    time.sleep(.05)
                self.assertIn("CSMS task", log.read_text())
                self.assertIsNone(proc.poll())
                self.assertNotIn("reports task", log.read_text())
                self.assertNotIn("CSMS finished", log.read_text())
                (self.root / "release").touch()
                self.assertEqual(proc.wait(timeout=10), 0, log.read_text())
            finally:
                (self.root / "release").touch()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        output = log.read_text()
        self.assertIn("preflight", output)
        self.assertIn('"satellite_console_approved": true', output)
        self.assertIn(str(self.csms), output)
        self.assertIn("--no-private-diag-probe", output)
        self.assertIn('"ocpp_discover_dhcp_enabled":false', output)
        self.assertIn('"ocpp_discover_wired_auto":false', output)
        self.assertLess(output.index("remote task"), output.index("CSMS task"))
        self.assertLess(output.index("CSMS finished"), output.index("reports task"))
        self.assertIn("service is-active ocpp-csms.service", output)
        self.assertIn("service is-active ocpp-discover.service", output)

    def test_failed_stage_stops_following_installers(self):
        for stage, code, forbidden in (("preflight", 3, "remote task"),
                                      ("csms", 4, "reports task")):
            with self.subTest(stage=stage):
                env = dict(self.env, FIXTURE_STAGE=stage)
                result = subprocess.run(self.command, env=env, capture_output=True,
                                        text=True, timeout=15)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertNotIn(forbidden, result.stdout)
                self.assertNotIn("service is-active", result.stdout)

    def test_no_install_without_explicit_apply(self):
        result = subprocess.run(self.command[:2], env=self.env, capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("preflight", result.stdout)


if __name__ == "__main__":
    unittest.main()
