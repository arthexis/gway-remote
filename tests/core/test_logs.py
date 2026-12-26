import json
import sys
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from gway_remote.attempts import mark, read_attempts
from gway_remote.logs import log_filename, read_log, sanitize, list_logs
from gway_remote.report_bundle import bundle


class LogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_read_legacy_capture(self):
        name = log_filename("ocpp-csms", "a" * 40)
        (self.root / "logs").mkdir()
        (self.root / "logs" / name).write_text("installation output\nwarning\n")
        text = read_log(self.root, "ocpp-csms", lines=2)
        self.assertIn("installation output", text)
        self.assertIn("warning", text)
        self.assertEqual(list_logs(self.root, "ocpp-csms")[0].name, name)

    def test_sanitize(self):
        value = "Authorization: Bearer abc123 token=secret https://user:pass@host/path"
        clean = sanitize(value)
        self.assertNotIn("abc123", clean)
        self.assertNotIn("secret", clean)
        self.assertNotIn("user:pass", clean)

    def test_export_bundle(self):
        name = log_filename("ocpp-csms", "a" * 40)
        (self.root / "logs").mkdir()
        (self.root / "logs" / name).write_text("token=supersecret\n")
        mark("ocpp-csms", "a" * 40, "failed", self.root, log=name, error="token=private")
        output = self.root / "artifact"
        summary = bundle(output, self.root, probe=lambda _: None)
        self.assertIn("ocpp-csms", summary)
        self.assertTrue((output / "status.json").is_file())
        exported = (output / "logs" / name).read_text()
        self.assertNotIn("supersecret", exported)
        self.assertNotIn("private", (output / "status.json").read_text())
        self.assertIn("[REDACTED]", exported)

    def test_report_cli_during_installation(self):
        from gway_remote import __main__ as cli, report_bundle, status
        name = "ocpp-csms"
        filename = log_filename(name, "b"*40)
        (self.root / "logs").mkdir()
        (self.root / "logs" / filename).write_text("incomplete output")
        mark(name, "b"*40, "started", self.root, log=filename)
        prior = (self.root / "attempt-ocpp-csms.json").read_bytes()
        output = self.root / "during"

        def sample(directory, **options):
            self.assertTrue(options["for_report"])
            return status.status(self.root, probe=lambda _: None, **options)

        with patch.object(sys, "argv", ["gway_remote", "report-bundle", "--output", str(output)]), \
             patch.object(report_bundle, "status", side_effect=sample) as observe, \
             patch("gway_remote.diagnostics._systemd", return_value={}), \
             patch("gway_remote.diagnostics.read_log", side_effect=AssertionError("unbound log read")), \
             patch("builtins.print"):
            cli.main()
        observe.assert_called_once()
        self.assertEqual((self.root / "attempt-ocpp-csms.json").read_bytes(), prior)
        self.assertFalse(list((output / "logs").iterdir()))
        for path in ("diagnostics.json", "summary.json", "status.json"):
            record = json.loads((output / path).read_text())
            item = next(row for row in record["components"] if row["name"] == name)
            self.assertEqual(item["installation"], "unknown")
            self.assertIsNone(item["log"])
            if path == "diagnostics.json":
                self.assertEqual(item["diagnosis"], "unknown")
                self.assertEqual(item["recent_installer_log"], "")

    def test_report_drops_health_when_the_release_moves(self):
        name = "ocpp-csms"
        revision = "a"*40

        def probe(target):
            nonlocal revision
            if target == name:
                revision = "b"*40
            return True

        output = self.root / "race"
        with patch("gway_remote.status.installed_revision",
                   side_effect=lambda target: revision if target == name else None), \
             patch("gway_remote.diagnostics._systemd", return_value={}):
            bundle(output, self.root, probe=probe)
        rows = json.loads((output / "status.json").read_text())["components"]
        item = next(row for row in rows if row["name"] == name)
        self.assertEqual(item["health"], "unknown")
        self.assertIsNone(item["installed_sha"])
        self.assertIsNone(item["deployment_evidence"]["activated_revision"])

    def test_report_rejects_log_from_another_attempt(self):
        filename = log_filename("ocpp-csms", "a"*40)
        (self.root / "logs").mkdir()
        (self.root / "logs" / filename).write_text("different attempt")
        mark("ocpp-csms", "b"*40, "failed", self.root, log=filename)
        output = self.root / "race"
        with patch("gway_remote.diagnostics._systemd", return_value={}):
            bundle(output, self.root, probe=lambda _: None)
        self.assertFalse(list((output / "logs").iterdir()))
        self.assertNotIn("different attempt", (output / "diagnostics.json").read_text())

    def test_invalid_component(self):
        with self.assertRaises(ValueError):
            log_filename("../other", "a" * 40)
        with self.assertRaises(ValueError):
            read_log(self.root, lines=0)


if __name__ == "__main__":
    unittest.main()
