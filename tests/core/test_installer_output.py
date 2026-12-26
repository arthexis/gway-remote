"""Isolated descriptor, receipt, journal and artifact contracts."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.attempts import attempted_shas, mark, read_attempts
from gway_remote.best_effort import _run_locked_attempt
from gway_remote.installer_output import capture_installation, KEEP_FAILURES, TAIL_BYTES
from gway_remote.logs import list_logs, log_filename, log_names, read_log
from gway_remote.report_bundle import bundle

NAME = "ocpp-csms"
SHA = "a" * 40


class InstallerOutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for attr in ("canary_health", "DeploymentSound", "installation_finished"):
            self.enterContext(patch("gway_remote.best_effort." + attr))
        self.socket = self.enterContext(patch("gway_remote.installer_output.socket.socket"))
        self.send = self.socket.return_value.__enter__.return_value.sendto

    def install(self, installer):
        return _run_locked_attempt(NAME, SHA, installer, self.root)

    def test_success_discards_two_streams_and_exposes_receipt(self):
        def installer(_):
            for fd in (1, 2):
                os.write(fd, b"routine\n" * 65536)
        self.install(installer)
        self.send.assert_not_called()
        self.assertEqual([p.name for p in self.root.iterdir()], ["attempt-ocpp-csms.json"])
        self.assertNotIn(b"routine", (self.root / "attempt-ocpp-csms.json").read_bytes())
        self.assertEqual(log_names(self.root), [read_attempts(self.root)[NAME]["log"]])
        self.assertIn("installed", read_log(self.root, NAME))
        self.assertEqual(attempted_shas(self.root), {NAME: SHA})

    def test_failure_journal_and_export_after_restart(self):
        def installer(_):
            subprocess.run([sys.executable, "-c", "print('TASK [token=PRIVATE]')"], check=True)
            os.write(2, b"fatal: failed to verify\n")
            raise RuntimeError("password=PRIVATE\nGWAY_COMPONENT=forged")
        with self.assertRaises(RuntimeError):
            self.install(installer)
        event, path = self.send.call_args.args
        self.assertEqual(path, "/run/systemd/journal/socket")
        self.assertEqual(event.count(b"\nGWAY_COMPONENT="), 1)
        for field in ("PRIORITY=3", "GWAY_COMPONENT=" + NAME, "GWAY_REVISION=" + SHA,
                      "GWAY_ATTEMPT=" + read_attempts(self.root)[NAME]["log"], "[REDACTED]"):
            self.assertIn(field.encode(), event)
        self.assertNotIn(b"PRIVATE", event)
        self.assertIn("fatal:", read_log(self.root, NAME))
        output = self.root / "artifact"
        with patch("gway_remote.report_bundle.diagnose", return_value={}):
            summary = bundle(output, self.root, probe=lambda _: None)
        self.assertIn("included", summary)
        exported = output / "logs" / read_attempts(self.root)[NAME]["log"]
        self.assertIn("TASK [token=[REDACTED]", exported.read_text())
        for p in self.root.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"PRIVATE", p.read_bytes())
        self.install(lambda _: None)
        self.assertNotIn("fatal:", read_log(self.root, NAME))

    def test_interruption_without_journal_restores_descriptors_and_keeps_identity(self):
        self.send.side_effect = FileNotFoundError()
        def installer(_):
            os.write(2, b"last milestone\n")
            raise KeyboardInterrupt()
        before = [os.fstat(fd).st_ino for fd in (1, 2)]
        with self.assertRaises(KeyboardInterrupt):
            self.install(installer)
        self.assertEqual(before, [os.fstat(fd).st_ino for fd in (1, 2)])
        self.assertEqual(read_attempts(self.root)[NAME]["status"], "started")
        self.assertEqual(attempted_shas(self.root), {NAME: SHA})
        self.assertIn("last milestone", read_log(self.root, NAME))
        output = self.root / "report"
        with patch("gway_remote.diagnostics._systemd", return_value={}):
            bundle(output, self.root, probe=lambda _: None)
        log = read_attempts(self.root)[NAME]["log"]
        self.assertIn("last milestone", (output / "logs" / log).read_text())
        self.assertIn("last milestone", (output / "diagnostics.json").read_text())

    def test_bounded_tail_and_retention_do_not_rotate_legacy_files(self):
        legacy = self.root / "logs" / log_filename(NAME, SHA)
        legacy.parent.mkdir()
        legacy.write_text("historical")
        def installer(_):
            os.write(2, b"token=" + b"PRIVATE" * TAIL_BYTES + b"\nlast line\n")
            raise RuntimeError("failed")
        for _ in range(KEEP_FAILURES + 2):
            with self.assertRaises(RuntimeError):
                self.install(installer)
        self.assertEqual(legacy.read_text(), "historical")
        files = list_logs(self.root, NAME)
        self.assertEqual(len(files), KEEP_FAILURES + 1)
        for path in set(files) - {legacy}:
            self.assertLessEqual(path.stat().st_size, TAIL_BYTES)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_text(), "[TRUNCATED]\nlast line\n")

    def test_restart_after_abrupt_exit_preserves_error_checkpoint(self):
        code = """
import os, sys
from gway_remote.installer_output import capture_installation
with capture_installation(*sys.argv[1:]):
    os.write(2, b'fatal: first failure\\n')
    os.write(2, b'progress\\n' * 131072)
    os._exit(17)
"""
        filename = log_filename(NAME, SHA)
        mark(NAME, SHA, "started", self.root, log=filename)
        result = subprocess.run([sys.executable, "-c", code, str(self.root), NAME, SHA,
                                 filename], timeout=15)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(attempted_shas(self.root), {NAME: SHA})
        self.assertIn("fatal: first failure", read_log(self.root, NAME))

    def test_missing_artifact_and_journal_leave_sanitized_failure_receipt(self):
        self.send.side_effect = BlockingIOError()
        def installer(_):
            raise RuntimeError('{"password": "PRIVATE VALUE"}')
        with patch("gway_remote.installer_output._persist", side_effect=OSError()), self.assertRaises(RuntimeError):
            self.install(installer)
        self.assertEqual(attempted_shas(self.root), {NAME: SHA})
        self.assertIn("failed", read_log(self.root, NAME))
        self.assertNotIn("PRIVATE", read_log(self.root, NAME))

    def test_bad_identity_rejected_before_capture(self):
        with self.assertRaises(ValueError):
            with capture_installation(self.root, NAME, SHA, "../other.log"):
                self.fail("unexpected admission")
