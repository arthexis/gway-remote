"""Exercise actual deploy dispatch with isolated host paths and fake executables."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.deployment.test_operator_maintenance_lock_1083 import fixture_checkout

ROOT = Path(__file__).resolve().parents[2]


class DeploymentModeTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.checkout = fixture_checkout(self.home)
        self.script = self.checkout / "deploy.sh"
        # Make Watchtower appear provisioned without reading installation state.
        self.helper = self.checkout / "gway_remote/deploy_entrypoint.py"
        self.helper.write_text(self.helper.read_text()
                               .replace("/etc/gway-mcp-gateway/", str(self.home) + "/gateway/")
                               .replace("/etc/systemd/system/", str(self.home) + "/systemd/")
                               .replace('Path("/opt/gway-mcp")', f'Path("{self.home}/mcp")')
                               .replace('Path("/opt/gway-remote")', f'Path("{self.home}/remote")'))
        for path in ("gateway", "systemd", "mcp", "remote", "bin"):
            (self.home / path).mkdir()
        (self.home / "gateway/link.env").touch()
        (self.home / "systemd/gway-mcp-link.service").touch()
        self.events = self.home / "events"
        for name, content in {
            "ansible-playbook": '#!/bin/sh\nif [ "$1" = --version ]; then echo "ansible [core 2.19.0]"; exit 0; fi\nprintf "%s\\n" "$@" >> "$EVENTS"\n',
            "systemctl": '#!/bin/sh\necho systemctl >> "$EVENTS"; echo enabled; exit 0\n',
        }.items():
            path = self.home / "bin" / name
            path.write_text(content)
            path.chmod(0o700)
        (self.checkout / "scripts/watchtower-mcp-transaction.sh").write_text(
            'watchtower_mcp_transaction() { echo transaction >> "$EVENTS"; exit 97; }\n')
        self.env = {**os.environ, "HOME": str(self.home), "EVENTS": str(self.events),
                    "PATH": str(self.home / "bin") + ":" + os.environ["PATH"]}
        for key in ("GWAY_REMOTE_SKIP_MCP", "GWAY_REMOTE_DEPLOY_LOCK_INHERITED",
                    "GWAY_REMOTE_FORCE_CLI_REPAIR"):
            self.env.pop(key, None)

    def invoke(self, *args):
        self.events.unlink(missing_ok=True)
        return subprocess.run(["sh", str(self.script), *args], env=self.env,
                              cwd=self.checkout, capture_output=True, text=True, timeout=10)

    def test_preview_never_enters_existing_watchtower_transaction(self):
        for flag in ("--check", "-C", "--syntax-check", "--list-tasks",
                     "--list-hosts", "--list-tags", "--help", "--version"):
            with self.subTest(flag=flag):
                result = self.invoke(flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                events = self.events.read_text().splitlines()
                self.assertIn(flag, events)
                self.assertNotIn("systemctl", events)
                self.assertNotIn("transaction", events)
                self.assertFalse((self.home / ".local/state/gway-remote/deployed-commit").exists())

    def test_invalid_modes_and_unsafe_overrides_fail_before_host_effects(self):
        for args in (("--unknown",), ("--stage-release", "--check"), ("--check", "--list-hosts"),
                     ("-i", "remote,"), ("-c", "ssh"), ("-e",),
                     ("--extra-vars", '{"ansible_connection":"ssh"}'),
                     ("-e", "@vars.json"), ("-e", "gway_remote_runner_user=root"),
                     ("--limit", "other"), ("--start-at-task", "install")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.events.exists())
                self.assertFalse((self.home / ".local/state/gway-remote").exists())

    def test_matching_marker_cannot_skip_with_mismatched_installed_bytes(self):
        # Replace only the fixed source verifier with controlled evidence in
        # this shell fixture (real committed bytes tested in controller suite).
        source = self.helper.read_text()
        source = source.replace("return installed_package_matches(ROOT, revision)",
                                'return (Path(os.environ["HOME"]) / "exact").is_file()')
        source = source.replace("/usr/local/bin/gway-remote", str(self.home / "bin/gway-remote"))
        self.helper.write_text(source)
        self.env["GWAY_REMOTE_SKIP_MCP"] = "1"
        for name, body in {
            "git": '#!/bin/sh\necho aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n',
            "hostname": '#!/bin/sh\necho fixture\n',
            "gway-remote": '#!/bin/sh\necho \'{"schema":"gway-remote/status/v1"}\'\n',
        }.items():
            path = self.home / "bin" / name
            path.write_text(body)
            path.chmod(0o700)
        state = self.home / ".local/state/gway-remote"
        state.mkdir(parents=True)
        (state / "deployed-commit").write_text("a" * 40 + "\n")
        result = self.invoke()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("gway_remote_force_cli_repair=true", self.events.read_text())
        self.assertNotIn("skipped Ansible", result.stdout)
        (self.home / "exact").touch()
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped Ansible", result.stdout)
        self.assertFalse(self.events.exists())
        # An ordinary installation with newly verified bytes may publish a
        # hint; an explicit role invocation must not overwrite it.
        (state / "deployed-commit").write_text("old\n")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state / "deployed-commit").read_text(), "a" * 40 + "\n")
        (state / "deployed-commit").write_text("explicit-old\n")
        result = self.invoke("-e", "gway_remote_minimal_bootstrap=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state / "deployed-commit").read_text(), "explicit-old\n")

    def test_unavailable_systemctl_state_cannot_dispatch_local_install(self):
        (self.home / "bin/systemctl").write_text(
            '#!/bin/sh\nexit 1\n')
        result = self.invoke()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("Cannot determine existing Watchtower service state", result.stderr)
        self.assertFalse(self.events.exists())

    def test_stage_and_explicit_local_bootstrap_stay_separate(self):
        result = self.invoke("--stage-release")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("systemctl", self.events.read_text())
        self.assertIn("stage-release.yml", self.events.read_text())
        # Explicit local provisioning on Watchtower must opt out of MCP.
        result = self.invoke("-e", '{"gway_remote_minimal_bootstrap":true}')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("transaction", self.events.read_text())


class CanonicalLockTests(unittest.TestCase):
    def test_wrong_home_is_denied_before_creating_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                ["sh", "-c", '. "$1"; operator_deploy_lock_acquire', "sh",
                 str(ROOT / "scripts/operator-deploy-lock.sh")],
                env={**os.environ, "HOME": temp}, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse((Path(temp) / ".local").exists())


if __name__ == "__main__":
    unittest.main()
