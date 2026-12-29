"""Behavioral tests: no real services, network requests or privileged writes."""
import io
import json
import pathlib
import socket
import stat
from types import SimpleNamespace
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

from gway_remote.deployment import deploy, health, local_api_token, SERVICE


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.executable = self.root / "gway-remote"
        self.executable.write_text("old")
        self.executable.chmod(0o750)
        # This suite observes bus metadata only. Keep the native socket
        # wherever available, including CI. Never open a service connection.
        bus = self.root / "bus"
        try:
            sock = socket.socket(socket.AF_UNIX)
        except PermissionError:
            bus.touch()
            original = pathlib.Path.stat

            def metadata(path, *args, **kwargs):
                info = original(path, *args, **kwargs)
                if path == bus and info.st_ino == inode:
                    return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600)
                return info

            inode = bus.stat().st_ino
            self.enterContext(patch.object(pathlib.Path, "stat", metadata))
        else:
            self.addCleanup(sock.close)
            sock.bind(str(bus))
        self.commands = []
        self.calls = []
        self.events = []
        self.fail_restart = False
        self.fail_probe = False

    def execute(self, *args):
        self.commands.append(args)
        if args[:3] == ("sudo", "-n", "cp"):
            pathlib.Path(args[-1]).write_bytes(pathlib.Path(args[-2]).read_bytes())
        if args[:3] == ("sudo", "-n", "install"):
            self.executable.write_bytes(pathlib.Path(args[-2]).read_bytes())
            self.executable.chmod(int(args[4], 8))
        if args[:3] == ("systemctl", "--user", "restart") and self.fail_restart:
            self.fail_restart = False
            raise RuntimeError("restart failed")

    def install(self):
        self.calls.append("install")
        self.executable.write_text("new")

    def probe(self, token):
        self.calls.append("health")
        if self.fail_probe:
            self.fail_probe = False
            raise RuntimeError("health failed")

    def run_deploy(self, token="secret"):
        return deploy(token=token, install=self.install, execute=self.execute,
                      probe=self.probe, executable=self.executable,
                      runtime=self.root, backup_dir=self.root, notify=self.events.append)

    @staticmethod
    def measurements(output):
        return [json.loads(line.removeprefix("controller_api_check "))
                for line in output.getvalue().splitlines() if line.startswith("controller_api_check ")]

    def test_timing_separates_activation_and_recovery_without_sensitive_details(self):
        with patch("sys.stderr", new_callable=io.StringIO) as output, patch(
                "gway_remote.deployment.time.monotonic_ns",
                side_effect=[0, 4_000_000, 12_999_999, 90_000_000, 99_000_000, 110_000_000]):
            self.fail_probe = True
            with self.assertRaisesRegex(RuntimeError, "health failed"):
                self.run_deploy()
        self.assertEqual(self.measurements(output), [
            {"phase": "activation", "healthy": False, "elapsed_ms": 12,
             "service_ms": 4, "probe_ms": 8, "probe_attempts": None, "scheduled_wait_ms": None},
            {"phase": "rollback", "healthy": True, "elapsed_ms": 20,
             "service_ms": 9, "probe_ms": 11, "probe_attempts": None, "scheduled_wait_ms": None},
        ])
        self.assertNotIn("secret", output.getvalue())
        self.assertNotIn("health failed", output.getvalue())

    def test_noop_probe_is_not_an_activation_sample(self):
        self.install = lambda: False
        with patch("sys.stderr", new_callable=io.StringIO) as output:
            self.run_deploy()
        sample, = self.measurements(output)
        self.assertEqual(sample["phase"], "noop")
        self.assertTrue(sample["healthy"])
        self.assertIsNone(sample["service_ms"])
        self.assertEqual(sample["probe_ms"], sample["elapsed_ms"])
        self.assertFalse(any("restart" in command for command in self.commands))

    def test_real_probe_retries_are_counted_without_extra_requests(self):
        pause = Mock()
        request = Mock(side_effect=[OSError("starting"), io.BytesIO(b'{"status":"starting"}'),
                                    io.BytesIO(b'{"status":"ok","api":"gway-remote/v1"}')])
        self.probe = lambda token: health(token, pause=pause, request=request)
        with patch("sys.stderr", new_callable=io.StringIO) as output:
            self.run_deploy()
        sample, = self.measurements(output)
        self.assertEqual(sample["probe_attempts"], 3)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(pause.call_count, 2)

    def test_builtin_probe_reports_scheduled_wait_without_real_sleep(self):
        self.probe = health
        responses = [urllib.error.URLError(ConnectionRefusedError()), ConnectionRefusedError(),
                     io.BytesIO(b'{"status":"ok","api":"gway-remote/v1"}')]
        with patch("urllib.request.urlopen", side_effect=responses), patch(
                "gway_remote.deployment.time.sleep") as sleep, patch(
                "sys.stderr", new_callable=io.StringIO) as output:
            self.run_deploy()
        sample, = self.measurements(output)
        self.assertEqual(sample["probe_attempts"], 3)
        self.assertEqual(sample["scheduled_wait_ms"], 1000)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 0.5])

    def test_restart_failure_does_not_imply_probe(self):
        self.fail_restart = True
        with patch("sys.stderr", new_callable=io.StringIO) as output:
            with self.assertRaisesRegex(RuntimeError, "restart failed"):
                self.run_deploy()
        failed, recovery = self.measurements(output)
        self.assertEqual(failed["service_ms"], failed["elapsed_ms"])
        self.assertIsNone(failed["probe_ms"])
        self.assertIsNone(failed["probe_attempts"])
        self.assertTrue(recovery["healthy"])

    def test_missing_boundary_preserves_total_and_verified_event(self):
        with patch("sys.stderr", new_callable=io.StringIO) as output, patch(
                "gway_remote.deployment.time.monotonic_ns", side_effect=[0, OSError(), 9_000_000]):
            self.run_deploy()
        sample, = self.measurements(output)
        self.assertEqual(sample["elapsed_ms"], 9)
        self.assertIsNone(sample["service_ms"])
        self.assertIsNone(sample["probe_ms"])
        self.assertEqual(self.events[-1], "deploy-verified")

    def test_timing_failure_does_not_change_service_outcome(self):
        with patch("gway_remote.deployment.time.monotonic_ns", side_effect=OSError), \
                patch("sys.stderr") as output:
            output.write.side_effect = BrokenPipeError
            self.run_deploy()
            self.assertEqual(self.events[-1], "deploy-verified")
            self.fail_restart = True
            with self.assertRaisesRegex(RuntimeError, "restart failed"):
                self.run_deploy()
            self.assertEqual(self.events[-1], "rollback-verified")

    def test_successful_deploy(self):
        self.run_deploy()
        self.assertEqual(self.events, ["deploy-started", "deploy-activated", "deploy-verified"])
        self.assertEqual(self.executable.read_text(), "new")
        self.assertEqual(self.calls, ["install", "health"])
        self.assertEqual(sum(c[-1] == SERVICE and "restart" in c for c in self.commands), 1)

    def test_receipt_only_after_authenticated_health(self):
        import hashlib
        verified = Mock(side_effect=lambda sha, digest: self.calls.append("receipt"))
        deploy(token="secret", install=self.install, execute=self.execute,
               probe=self.probe, executable=self.executable, runtime=self.root,
               backup_dir=self.root, notify=self.events.append, revision="a" * 40,
               record_verified=verified)
        self.assertEqual(self.calls, ["install", "health", "receipt"])
        verified.assert_called_once_with("a" * 40, hashlib.sha256(b"new").hexdigest())

    def test_receipt_not_written_on_skip_or_failed_health(self):
        verified = Mock()
        args = dict(token="secret", execute=self.execute, probe=self.probe,
                    executable=self.executable, runtime=self.root,
                    backup_dir=self.root, notify=self.events.append,
                    revision="a" * 40, record_verified=verified)
        deploy(install=lambda: False, **args)
        self.fail_probe = True
        with self.assertRaisesRegex(RuntimeError, "health failed"):
            deploy(install=self.install, **args)
        verified.assert_not_called()
        self.assertEqual(self.executable.read_text(), "old")

    def test_receipt_failure_uses_existing_rollback(self):
        verified = Mock(side_effect=ValueError("receipt failure"))
        with self.assertRaisesRegex(ValueError, "receipt failure"):
            deploy(token="secret", install=self.install, execute=self.execute,
                   probe=self.probe, executable=self.executable, runtime=self.root,
                   backup_dir=self.root, notify=self.events.append,
                   revision="a" * 40, record_verified=verified)
        self.assertEqual(self.executable.read_text(), "old")
        self.assertIn("rollback-verified", self.events)
        self.assertNotIn("deploy-verified", self.events)

    def test_default_notifier_receives_requested_revision(self):
        revision = "a" * 34 + "123abc"
        with patch("gway_remote.deployment.DeploymentSound") as factory:
            deploy(token="secret", install=self.install, execute=self.execute,
                   probe=self.probe, executable=self.executable, runtime=self.root,
                   backup_dir=self.root, revision=revision)
        factory.assert_called_once_with("gway-remote", revision=revision)
        self.assertEqual([call.args[0] for call in factory.return_value.call_args_list],
                         ["deploy-started", "deploy-activated", "deploy-verified"])

    def test_unchanged_healthy_install_skips_restart(self):
        def unchanged():
            self.calls.append("install")
            return False

        self.install = unchanged
        self.run_deploy()
        self.assertEqual(self.executable.read_text(), "old")
        self.assertEqual(self.calls, ["install", "health"])
        self.assertEqual(self.events, ["deploy-started", "deploy-skipped"])
        self.assertFalse(any("restart" in command for command in self.commands))

    def test_unchanged_install_with_failed_health_does_not_report_success(self):
        def unchanged():
            return False

        self.install = unchanged
        self.fail_probe = True
        with self.assertRaisesRegex(RuntimeError, "health failed"):
            self.run_deploy()
        self.assertNotIn("deploy-skipped", self.events)

        self.assertEqual(self.events, ["deploy-started", "deploy-failed"])
        self.assertEqual(self.calls, ["health"])
        self.assertFalse(any("restart" in c or "install" in c for c in self.commands))

    def test_repeat_preserves_receipt_and_rechecks_health_without_reactivation(self):
        receipt = Mock()
        args = dict(token="secret", execute=self.execute, probe=self.probe,
                    executable=self.executable, runtime=self.root, backup_dir=self.root,
                    notify=self.events.append, revision="a" * 40, record_verified=receipt)
        deploy(install=self.install, **args)
        before = self.executable.stat()
        deploy(install=lambda: False, **args)
        self.fail_probe = True
        with self.assertRaisesRegex(RuntimeError, "health failed"):
            deploy(install=lambda: False, **args)
        receipt.assert_called_once()
        self.assertEqual(self.calls, ["install", "health", "health", "health"])
        self.assertEqual(sum("restart" in c for c in self.commands), 1)
        self.assertEqual(self.executable.stat().st_ctime_ns, before.st_ctime_ns)
        self.assertEqual(self.events[-1], "deploy-failed")
        self.assertNotIn("rollback-started", self.events)

    def test_drift_during_failed_noop_probe_still_rolls_back(self):
        self.install = lambda: False
        probe = self.probe

        def drift(token):
            if not self.calls:
                self.executable.chmod(0o700)
            probe(token)

        self.probe = drift
        self.fail_probe = True
        with self.assertRaisesRegex(RuntimeError, "executable differs"):
            self.run_deploy()
        self.assertEqual(self.events[-1], "rollback-verified")
        self.assertEqual(self.executable.stat().st_mode & 0o777, 0o750)
        self.assertEqual(sum("restart" in c for c in self.commands), 1)

    def test_missing_token_fails_before_install(self):
        with self.assertRaises(ValueError):
            self.run_deploy(token="")
        self.assertEqual(self.calls, [])

    def test_missing_bus_fails_before_install(self):
        (self.root / "bus").unlink()
        with self.assertRaises(RuntimeError):
            self.run_deploy()
        self.assertEqual(self.calls, [])

    def test_regular_file_is_not_a_bus(self):
        fake = self.root / "regular"
        fake.touch()
        fake.replace(self.root / "bus")
        with self.assertRaisesRegex(RuntimeError, "Systemd user bus unavailable"):
            self.run_deploy()
        self.assertEqual(self.calls, [])

    def test_backup_failure_prevents_install(self):
        def fail_copy(*args):
            if args[:3] == ("sudo", "-n", "cp"):
                raise PermissionError("backup denied")
            self.execute(*args)
        with self.assertRaisesRegex(PermissionError, "backup denied"):
            deploy(token="secret", install=self.install, execute=fail_copy,
                   probe=self.probe, executable=self.executable,
                   runtime=self.root, backup_dir=self.root, notify=self.events.append)
        self.assertEqual(self.executable.read_text(), "old")
        self.assertEqual(self.calls, [])

    def test_symlink_candidate_is_rejected_before_activation(self):
        def substitute():
            other = self.root / "other"
            other.write_text("new")
            self.executable.unlink()
            self.executable.symlink_to(other)

        # Model install replacing the destination rather than following a link.
        execute = self.execute

        def restore(*args):
            if args[:3] == ("sudo", "-n", "install"):
                self.executable.unlink()
            execute(*args)

        self.execute = restore
        self.install = substitute
        with self.assertRaises(OSError):
            self.run_deploy()
        self.assertNotIn("deploy-activated", self.events)
        self.assertEqual(self.events[-1], "rollback-verified")
        self.assertEqual(self.executable.read_text(), "old")

    def test_corrupt_copy_prevents_install(self):
        execute = self.execute

        def corrupt_copy(*args):
            execute(*args)
            if args[:3] == ("sudo", "-n", "cp"):
                pathlib.Path(args[-1]).write_text("invalid")

        self.execute = corrupt_copy
        with self.assertRaisesRegex(RuntimeError, "backup"):
            self.run_deploy()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.events, [])
        self.assertEqual(self.executable.read_text(), "old")

    def test_backup_changed_during_install_is_never_restored(self):
        def broken():
            next(self.root.glob("*/previous")).write_text("invalid")
            raise RuntimeError("install failed")

        self.install = broken
        with self.assertRaisesRegex(RuntimeError, "rollback verification failed"):
            self.run_deploy()
        self.assertEqual(self.events[-1], "rollback-failed")
        self.assertFalse(any("install" in c or "restart" in c for c in self.commands))

    def test_bad_restore_stops_before_restart(self):
        execute = self.execute
        self.fail_probe = True

        def wrong_bytes(*args):
            execute(*args)
            if args[:3] == ("sudo", "-n", "install"):
                self.executable.write_text("invalid")

        self.execute = wrong_bytes
        with self.assertRaisesRegex(RuntimeError, "rollback verification failed"):
            self.run_deploy()
        self.assertEqual(sum("restart" in c for c in self.commands), 1)
        self.assertEqual(self.events[-1], "rollback-failed")
        self.assertEqual(self.calls, ["install", "health"])

    def test_mode_drift_during_recovery_invalidates_health(self):
        self.fail_probe = True
        probe = self.probe

        def drift(token):
            probe(token)
            self.executable.chmod(0o700)

        self.probe = drift
        with self.assertRaisesRegex(RuntimeError, "rollback verification failed"):
            self.run_deploy()
        self.assertEqual(self.events[-1], "rollback-failed")
        self.assertNotIn("rollback-verified", self.events)

    def test_false_noop_cannot_leave_changed_bytes(self):
        def unchanged():
            self.executable.write_text("unexpected")
            return False

        self.install = unchanged
        with self.assertRaisesRegex(RuntimeError, "executable"):
            self.run_deploy()
        self.assertNotIn("deploy-skipped", self.events)
        self.assertEqual(self.events[-1], "rollback-verified")
        self.assertEqual(self.executable.read_text(), "old")

    def test_failed_install_rolls_back(self):
        def broken():
            self.executable.write_text("broken")
            raise RuntimeError("install failed")
        self.install = broken
        with self.assertRaisesRegex(RuntimeError, "install failed"):
            self.run_deploy()
        self.assertEqual(self.executable.read_text(), "old")
        self.assertEqual(self.executable.stat().st_mode & 0o777, 0o750)
        self.assertTrue(any(c[:3] == ("sudo", "-n", "chown") and c[-1] == str(self.executable) for c in self.commands))

    def test_failed_restart_rolls_back(self):
        self.fail_restart = True
        with self.assertRaisesRegex(RuntimeError, "restart failed"):
            self.run_deploy()
        self.assertEqual(self.executable.read_text(), "old")
        self.assertEqual(sum("restart" in c for c in self.commands), 2)

    def test_failed_health_rolls_back(self):
        self.fail_probe = True
        with self.assertRaisesRegex(RuntimeError, "health failed"):
            self.run_deploy()
        self.assertEqual(self.executable.read_text(), "old")
        self.assertEqual(self.calls, ["install", "health", "health"])
        self.assertEqual(self.events, ["deploy-started", "deploy-activated", "deploy-failed", "rollback-started", "rollback-verified"])

    def test_failed_rollback_is_reported(self):
        self.fail_probe = True
        def broken(*args):
            if args[:3] == ("sudo", "-n", "install"):
                raise PermissionError("restore denied")
            self.execute(*args)
        with self.assertRaisesRegex(RuntimeError, "rollback verification failed"):
            deploy(token="secret", install=self.install, execute=broken,
                   probe=self.probe, executable=self.executable,
                   runtime=self.root, backup_dir=self.root, notify=self.events.append)


    def test_failed_recovery_emits_critical_without_verified_event(self):
        def unhealthy(token):
            raise RuntimeError("health failed")
        self.probe = unhealthy
        with self.assertRaisesRegex(RuntimeError, "rollback verification failed"):
            self.run_deploy()
        self.assertEqual(self.events, ["deploy-started", "deploy-activated", "deploy-failed",
                                      "rollback-started", "rollback-failed"])

    def test_sound_failure_cannot_fail_deployment(self):
        deploy(token="secret", install=self.install, execute=self.execute,
               probe=self.probe, executable=self.executable, runtime=self.root,
               backup_dir=self.root, notify=Mock(side_effect=RuntimeError("audio unavailable")))
        self.assertEqual(self.executable.read_text(), "new")

    def test_local_api_token_reads_existing_environment_file(self):
        env = self.root / "mobile-api.env"
        env.write_text('# comment\nOTHER=value\nGWAY_REMOTE_API_TOKEN="test-secret"\n')
        execute = Mock(return_value=Mock(stdout=f"{env} (ignore_errors=no)\n"))
        self.assertEqual(local_api_token(execute=execute), "test-secret")
        execute.assert_called_once_with(
            ["systemctl", "--user", "show", SERVICE, "--property=EnvironmentFiles", "--value"],
            check=True, capture_output=True, text=True,
        )

    def test_local_api_token_rejects_ambiguous_environment_files(self):
        env = self.root / "mobile-api.env"
        env.write_text("GWAY_REMOTE_API_TOKEN=test-secret\n")
        for output in ("", f"{env} (ignore_errors=no) {env} (ignore_errors=yes)"):
            with self.subTest(output=output):
                with self.assertRaisesRegex(RuntimeError, "Expected one"):
                    local_api_token(execute=Mock(return_value=Mock(stdout=output)))

    def test_local_api_token_rejects_missing_or_duplicate_tokens(self):
        env = self.root / "mobile-api.env"
        execute = Mock(return_value=Mock(stdout=f"{env} (ignore_errors=no)"))
        for content in ("OTHER=value\n", "GWAY_REMOTE_API_TOKEN=\n",
                        "GWAY_REMOTE_API_TOKEN=one\nGWAY_REMOTE_API_TOKEN=two\n"):
            with self.subTest(content=content):
                env.write_text(content)
                with self.assertRaisesRegex(RuntimeError, "credential unavailable or ambiguous"):
                    local_api_token(execute=execute)


class HealthRetryTests(unittest.TestCase):
    def exhausted(self, failures):
        waits = []
        request = Mock(side_effect=failures)
        with self.assertRaisesRegex(RuntimeError, "health check failed"):
            health("fixture", pause=waits.append, request=request)
        self.assertEqual(request.call_count, 15)
        self.assertEqual(len(waits), 14)
        self.assertEqual(sum(waits), 14)
        return waits

    def test_refused_startup_preserves_last_attempt(self):
        self.assertEqual(self.exhausted(ConnectionRefusedError()),
                         [0.5] * 8 + [1] * 2 + [2] * 4)

    def test_mixed_failures_only_shorten_refusals(self):
        failures = [ConnectionRefusedError(), TimeoutError(), ValueError(),
                    urllib.error.URLError(ConnectionRefusedError())] + [OSError()] * 11
        self.assertEqual(self.exhausted(failures), [0.5, 1, 1, 0.5] + [1] * 6 + [1.25] * 4)

    def test_http_error_and_custom_limit_retain_cadence(self):
        error = urllib.error.HTTPError("http://fixture", 403, "denied", {}, None)
        self.assertEqual(self.exhausted(error), [1] * 14)
        waits = []
        with self.assertRaises(RuntimeError):
            health("fixture", attempts=3, pause=waits.append, request=Mock(side_effect=ConnectionRefusedError()))
        self.assertEqual(waits, [1, 1])


if __name__ == "__main__":
    unittest.main()
