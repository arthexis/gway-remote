"""Exercise the advisory unit check without a service manager or a live node."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CHECK = runpy.run_path(str(ROOT / "scripts/check-fleet-lcd-release.py"))
SERVICE, TIMER = CHECK["SERVICE"], CHECK["TIMER"]


class FleetLCDReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.values = {}
        for name in (SERVICE, TIMER):
            path = self.directory / name
            path.write_bytes((CHECK["SOURCE"] / name).read_bytes())
            path.chmod(0o644)
            self.values[name] = dict(LoadState="loaded", FragmentPath=str(path),
                                     DropInPaths="", NeedDaemonReload="no", ActiveState="active")
        self.values[SERVICE].update(ActiveState="inactive", ExecStart=(
            "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -B -m "
            "gway_remote.fleet_lcd_notifications --once ; ignore_errors=no ; }"))

    def report(self):
        return CHECK["inspect"](self.directory, self.values.__getitem__)

    def test_aligned_does_not_require_running_oneshot(self):
        self.assertEqual(self.report()["state"], "aligned")

    def test_old_file_and_old_manager_are_distinct(self):
        path = self.directory / SERVICE
        expected = path.read_bytes()
        path.write_bytes(expected.replace(b" -B ", b" "))
        self.assertEqual(self.report()["units"][SERVICE]["disk"], "different")
        self.values[SERVICE]["ExecStart"] = self.values[SERVICE]["ExecStart"].replace(" -B ", " ")
        self.values[SERVICE]["DropInPaths"] = "private"
        row = self.report()["units"][SERVICE]
        self.assertEqual(row["command"], "command-mismatch")
        self.assertEqual(row["drop_ins"], "present")
        self.assertNotIn("private", json.dumps(row))
        self.values[SERVICE]["DropInPaths"] = ""
        path.write_bytes(expected)
        self.assertEqual(self.report()["state"], "review")

    def test_missing_is_optional_only_when_both_absent(self):
        for name in (SERVICE, TIMER):
            (self.directory / name).unlink()
            self.assertEqual(self.report()["state"], "review")
            self.values[name] = {"LoadState": "not-found"}
        self.assertEqual(self.report()["state"], "absent")

    def test_untrusted_or_stale_unit_is_never_aligned(self):
        for name, key, value in (
            (SERVICE, "DropInPaths", "private"), (TIMER, "FragmentPath", "private"),
            (TIMER, "NeedDaemonReload", "yes"), (TIMER, "ActiveState", "inactive"),
            (SERVICE, "ExecStart", self.values[SERVICE]["ExecStart"] * 2),
            (SERVICE, "ExecStart", "private"), (SERVICE, "LoadState", "masked"),
        ):
            with self.subTest(key=key), patch.dict(self.values[name], {key: value}):
                result = self.report()
                self.assertEqual(result["state"], "review")
                self.assertNotIn("private", json.dumps(result))

    def test_symlink_not_followed(self):
        path = self.directory / TIMER
        path.unlink()
        path.symlink_to(CHECK["SOURCE"] / TIMER)
        self.assertEqual(self.report()["units"][TIMER]["disk"], "unmanaged")

    def test_manager_failure_is_bounded_and_sanitized(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 3)) as run:
            result = CHECK["inspect"](self.directory)
        self.assertEqual(result["state"], "review")
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(run.call_count, 2)
        for call, unit in zip(run.call_args_list, (SERVICE, TIMER)):
            self.assertEqual(call.args[0][:3], ["/usr/bin/systemctl", "--user", "show"])
            self.assertEqual(call.args[0][-1], unit)
            self.assertEqual(call.kwargs["timeout"], 3)

    def test_only_local_job_reports_after_success(self):
        workflow = (ROOT / ".github/workflows/deploy-backend.yml").read_text()
        command = "/usr/bin/python3 -I -B scripts/check-fleet-lcd-release.py"
        self.assertEqual(workflow.count(command), 1)
        local = workflow.split("\n  deploy-local:\n")[1].split("\n  deploy-watchtower-parallel:")[0]
        self.assertLess(local.index("bash scripts/deploy-backend-local.sh"), local.index("if ! " + command))
        self.assertIn("::warning::", local)
