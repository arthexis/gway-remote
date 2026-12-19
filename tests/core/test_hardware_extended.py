"""Extended telemetry remains opt-in, bounded and nullable."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from gway_remote import hardware_extended as hw
from gway_remote.cli.operations import dispatch, register


class ExtendedHardwareTests(TestCase):
    def test_cpu_excludes_guest_and_iowait_is_idle(self):
        with patch.object(hw, "_cpu_times", side_effect=[
            (10, 0, 5, 100, 0, 0, 0, 0),
            (20, 0, 15, 160, 20, 0, 0, 0),
        ]), patch.object(hw.time, "sleep") as sleep:
            self.assertEqual(hw.cpu_utilization(), 20.0)
            sleep.assert_called_once_with(0.1)

    def test_proc_stat_parsing_and_counter_reset(self):
        with TemporaryDirectory() as d:
            p = Path(d) / "stat"
            p.write_text("cpu 1 2 3 4 5 6 7 8 9 10\n")
            self.assertEqual(hw._cpu_times(p), (1, 2, 3, 4, 5, 6, 7, 8))
            p.write_text("cpu 1 2\n")
            self.assertIsNone(hw._cpu_times(p))
        with patch.object(hw, "_cpu_times", side_effect=[(2,)*8, (1,)*8]), patch.object(hw.time, "sleep"):
            self.assertIsNone(hw.cpu_utilization())

    def test_disk_space_accounts_for_reserved_blocks(self):
        with patch.object(hw.shutil, "disk_usage", return_value=(1000, 600, 350)):
            self.assertEqual(hw.filesystem("/data"), {
                "path": "/data", "total_bytes": 1000, "used_bytes": 600,
                "free_bytes": 350, "used_percent": 60.0, "free_percent": 35.0})
        with patch.object(hw.shutil, "disk_usage", side_effect=OSError):
            self.assertIsNone(hw.filesystem("/absent")["total_bytes"])

    def test_validate_paths(self):
        self.assertEqual(hw.validate_filesystems(["/a", "/a", "/b"]), ["/a", "/b"])
        for paths in (["relative"], ["/a\n"], ["/a"]*9):
            with self.assertRaises(ValueError):
                hw.validate_filesystems(paths)

    def test_gpio_runtime_presence(self):
        with TemporaryDirectory() as d:
            p = Path(d)
            (p / "dev").mkdir()
            (p / "dev/i2c-1").touch()
            (p / "sys/bus/w1/devices").mkdir(parents=True)
            self.assertEqual(hw.interfaces(p / "dev", p / "sys"),
                             {"i2c": True, "spi": False, "uart": False, "1wire": True})

    def test_journal_counts_only_bounded_sample(self):
        lines = [{"PRIORITY": "3", "_SYSTEMD_UNIT": "a.service"}]*300
        lines += [{"PRIORITY": "4", "MESSAGE": "must not appear"}]
        with patch.object(hw, "_command", return_value="\n".join(map(json.dumps, lines))) as cmd:
            result = hw.journal_statistics()
        self.assertEqual(result["sampled"], 300)
        self.assertEqual(result["errors"], 299)
        self.assertEqual(result["warnings"], 1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["error_source"], "a.service")
        self.assertIn("--lines=301", cmd.call_args.args[0])
        self.assertNotIn("MESSAGE", str(result))

    def test_journal_and_failed_units_unavailable(self):
        for raw in (None, "invalid"):
            with patch.object(hw, "_command", return_value=raw):
                self.assertIsNone(hw.journal_statistics()["errors"])
                self.assertIsNone(hw.failed_units())
        with patch.object(hw, "_command", return_value=""):
            self.assertEqual(hw.journal_statistics()["errors"], 0)
            self.assertEqual(hw.failed_units(), 0)
        with patch.object(hw, "_command", return_value="a.service loaded failed failed A\n"):
            self.assertEqual(hw.failed_units(), 1)
        with patch.object(hw.subprocess, "run", side_effect=OSError):
            self.assertIsNone(hw._command(["systemctl"]))

    def test_extended_preserves_base_and_memory_semantics(self):
        base = {"schema": "gway-remote/hardware/v1", "host": {"memory": {
            "total_bytes": 1000, "available_bytes": 300}}}
        with patch.object(hw, "inspect_v1", return_value=base), \
             patch.object(hw, "cpu_utilization", return_value=4.0), \
             patch.object(hw, "filesystem", side_effect=lambda p: {"path": p}), \
             patch.object(hw, "interfaces", return_value={}), \
             patch.object(hw, "journal_statistics", return_value={}), \
             patch.object(hw, "failed_units", return_value=None):
            report = hw.inspect_extended(["/data", "/data"])
        self.assertEqual(report["schema"], "gway-remote/hardware/v1")
        self.assertEqual(report["host"]["memory"]["available_bytes"], 300)
        self.assertEqual(report["extended"]["memory_used_bytes"], 700)
        self.assertEqual(report["extended"]["filesystems"], [{"path": "/"}, {"path": "/data"}])

    def test_cli_opt_in_and_legacy(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers(dest="command"), (), ("hardware",))
        for flags in (["--extended"], ["--filesystem", "/data"]):
            args = parser.parse_args(["hardware", "--json", *flags])
            with patch.object(hw, "inspect_extended", return_value={"ok": True}) as ext, \
                 patch("builtins.print"):
                self.assertTrue(dispatch(args, parser))
                ext.assert_called_once_with(args.filesystem)
        with patch("gway_remote.hardware_diagnostics.inspect", return_value={"ok": True}) as old, \
             patch.object(hw, "inspect_extended") as ext, patch("builtins.print"):
            self.assertTrue(dispatch(SimpleNamespace(command="hardware", json=True), parser))
            old.assert_called_once_with()
            ext.assert_not_called()
