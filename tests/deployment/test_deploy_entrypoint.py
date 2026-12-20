"""Offline behavior of deploy.sh's Python preflight and verification helpers."""
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote import deploy_entrypoint as entry
from gway_remote.node_exec_identity import required_selected_user

SHA = "f" * 40


class DeploymentPreflightTests(unittest.TestCase):
    def test_modes_and_extra_vars(self):
        for args, mode in (
            ([], "ordinary"),
            (["--stage-release"], "stage"),
            (["-e", '{"gway_remote_minimal_bootstrap":true}', "-C"], "preview"),
            (["--extra-vars=nm_uplink_action=plan", "-vv"], "ordinary"),
        ):
            self.assertEqual(entry.deployment_mode(args), mode)
        for args in (
            ["--stage-release", "-v"], ["--check", "--version"], ["--extra-vars"],
            ["--extra-vars", '{"gway_remote_runner_user":"root"}'],
            ["--extra-vars", "gway_remote_minimal_bootstrap=true ansible_connection=ssh"],
            ["--inventory", "other"], ["-e", "@vars.yml"],
        ):
            with self.subTest(args=args), self.assertRaises(entry.DeploymentError):
                entry.deployment_mode(args)

    def test_preflight_rejects_invalid_before_ansible(self):
        with patch.object(entry.shutil, "which") as which:
            with self.assertRaises(entry.DeploymentError):
                entry.preflight(["--unknown"])
            which.assert_not_called()

    def test_version_requires_successful_minimum(self):
        self.assertEqual(entry.ansible_version("ansible-playbook [core 2.12.0]"), (2, 12))
        self.assertIsNone(entry.ansible_version("unknown"))
        with patch.object(entry.os, "getuid", return_value=1000), \
                patch.object(entry.shutil, "which", return_value="/bin/ansible-playbook"), \
                patch.object(entry.subprocess, "run",
                             side_effect=subprocess.CalledProcessError(1, "ansible")):
            with self.assertRaisesRegex(entry.DeploymentError, "2.12 or newer"):
                entry.preflight([])

    def test_pending_journals_precede_skip_and_profile(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"GWAY_REMOTE_SKIP_MCP": "1"}):
            root = Path(temp)
            mcp = root / "mcp"
            pkg = root / "pkg"
            mcp.mkdir()
            pkg.mkdir()
            with patch.object(entry, "WATCHTOWER_ROOT", mcp), patch.object(entry, "PACKAGE_ROOT", pkg):
                for path in (mcp / ".runtime-transition.json", pkg / ".executor-update.json"):
                    path.symlink_to(root / "missing")
                    with self.assertRaises(entry.DeploymentError) as caught:
                        entry.ordinary_profile([])
                    self.assertEqual(caught.exception.code, 3)
                    path.unlink()
                self.assertEqual(entry.ordinary_profile([]), "local")

    def test_watchtower_profile_requires_standalone_default_and_known_state(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "GWAY_REMOTE_SKIP_MCP": "0", "GWAY_REMOTE_DEPLOY_LOCK_INHERITED": "0"
        }):
            root = Path(temp)
            link, unit = root / "link.env", root / "link.service"
            link.touch()
            unit.touch()
            with patch.object(entry, "WATCHTOWER_ROOT", root), patch.object(entry, "PACKAGE_ROOT", root), \
                    patch.object(entry, "WATCHTOWER_LINK", link), patch.object(entry, "WATCHTOWER_UNIT", unit), \
                    patch.object(entry.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="enabled\n")) as run:
                self.assertEqual(entry.ordinary_profile([]), "watchtower")
                with self.assertRaises(entry.DeploymentError):
                    entry.ordinary_profile(["-v"])
                with patch.dict(os.environ, {"GWAY_REMOTE_DEPLOY_LOCK_INHERITED": "1"}):
                    with self.assertRaises(entry.DeploymentError):
                        entry.ordinary_profile([])
                for state in ("disabled", "masked", "masked-runtime"):
                    run.return_value = subprocess.CompletedProcess([], 1, stdout=state + "\n")
                    self.assertEqual(entry.ordinary_profile([]), "local")
                for code, state in ((1, ""), (1, "not-found"), (0, "static"),
                                    (0, ""), (1, "enabled"), (0, "disabled")):
                    with self.subTest(code=code, state=state):
                        run.return_value = subprocess.CompletedProcess([], code, stdout=state)
                        with self.assertRaisesRegex(entry.DeploymentError, "Cannot determine"):
                            entry.ordinary_profile([])
                run.side_effect = subprocess.TimeoutExpired("systemctl", 30)
                with self.assertRaisesRegex(entry.DeploymentError, "Cannot determine"):
                    entry.ordinary_profile([])


class DeploymentVerificationTests(unittest.TestCase):
    def test_missing_or_symlink_explicit_identity_never_returns_legacy_default(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "executor-identity.json"
            with self.assertRaises(OSError):
                required_selected_user(config)
            config.symlink_to("/nonexistent")
            with self.assertRaises(OSError):
                required_selected_user(config)

    def test_explicit_identity_requires_exact_bounded_protected_policy(self):
        # Simulate root ownership only for the disposable file descriptors.
        # Contents, mode, no-follow open and bounded reads are real.
        real_stat = os.fstat
        def root_owned(fd):
            return SimpleNamespace(st_uid=0, st_mode=real_stat(fd).st_mode)
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "executor-identity.json"
            with patch("gway_remote.node_exec_identity.os.fstat", side_effect=root_owned), \
                    patch("gway_remote.node_exec_identity.validated_account",
                          return_value=SimpleNamespace(pw_name="arthe")) as account:
                config.write_text('{"user":"arthe"}')
                config.chmod(0o644)
                self.assertEqual(required_selected_user(config), "arthe")
                account.assert_called_once_with("arthe")
                for raw in ('{"user":"arthe","extra":1}', " " * 1025):
                    config.write_text(raw)
                    with self.assertRaises(ValueError):
                        required_selected_user(config)
                config.write_text('{"user":"arthe"}')
                config.chmod(0o666)
                with self.assertRaises(PermissionError):
                    required_selected_user(config)
                config.unlink()
                config.symlink_to("/nonexistent")
                with self.assertRaises(OSError):
                    required_selected_user(config)

    def test_worker_import_requires_protected_selection_and_fixed_package_path(self):
        with patch.object(entry.subprocess, "check_output", return_value="gway-005\n"), \
                patch.object(entry, "required_selected_user", side_effect=FileNotFoundError), \
                patch.object(entry.subprocess, "run") as run:
            self.assertFalse(entry.verify_node_worker_import())
            run.assert_not_called()
        with patch.object(entry.subprocess, "check_output", return_value="gway-005\n"), \
                patch.object(entry, "required_selected_user", return_value="gway-exec"), \
                patch.object(entry.pwd, "getpwuid") as account, \
                patch.object(entry.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            account.return_value.pw_name = "arthe"
            self.assertTrue(entry.verify_node_worker_import())
            command = run.call_args.args[0]
            self.assertEqual(command[:7], ["sudo", "-n", "-u", "gway-exec", "/usr/bin/python3", "-I", "-B"])
            self.assertIn("/opt/gway-remote/gway_remote/node_exec_worker.py", command[-1])
            self.assertEqual(run.call_args.kwargs["cwd"], "/")

    def test_matching_hint_and_bytes_do_not_mask_failed_status(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"GWAY_REMOTE_FORCE_CLI_REPAIR": "0"}):
            root = Path(temp)
            marker = root / "marker"
            marker.write_text(SHA + "\n")
            with patch.object(entry, "marker_path", return_value=marker), \
                    patch.object(entry, "PACKAGE_ROOT", root), patch.object(entry.os, "access", return_value=True), \
                    patch.object(entry, "verify_installed_source", return_value=True), \
                    patch.object(entry, "verify_node_worker_import") as worker, \
                    patch.object(entry.subprocess, "run", side_effect=subprocess.CalledProcessError(4, "status")):
                self.assertFalse(entry.can_skip(SHA))
                worker.assert_not_called()

    def test_cannot_publish_hint_without_verified_source(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "hint"
            marker.write_text("old")
            with patch.object(entry, "marker_path", return_value=marker), \
                    patch.object(entry, "verify_installed_source", return_value=False):
                with self.assertRaises(entry.DeploymentError):
                    entry.record_installed_revision(SHA)
                self.assertEqual(marker.read_text(), "old")


if __name__ == "__main__":
    unittest.main()
