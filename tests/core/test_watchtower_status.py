import json
from unittest import TestCase
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

from gway_remote import watchtower_status as status


class HostFacts(TestCase):
    def test_missing_and_no_writes(self):
        with patch("builtins.open", side_effect=PermissionError("secret")) as opened, \
                patch.object(status.os, "statvfs", side_effect=OSError), \
                patch.object(status.Path, "lstat", side_effect=OSError), \
                patch.object(status.subprocess, "run", side_effect=FileNotFoundError) as run, \
                patch("sqlite3.connect") as connect:
            report = status.snapshot()
        self.assertEqual(report["state"], "partial")
        self.assertEqual(report["unavailable"]["memory"], "denied")
        self.assertEqual(report["unavailable"]["services"], "unavailable")
        self.assertNotIn("secret", json.dumps(report))
        self.assertTrue(all(c.args[1] == "rb" for c in opened.call_args_list))
        self.assertEqual(run.call_args.args[0][-2:], list(status._UNITS))
        connect.assert_not_called()

    def test_units_and_invalid_metrics(self):
        with patch.object(status, "_read", return_value=(
                "MemTotal: 100 kB\nMemAvailable: 40 kB\nSwapTotal: 10 kB\nSwapFree: 7 kB")):
            self.assertEqual(status._memory()["swap_used_bytes"], 3072)
        with patch.object(status, "_read", return_value="pswpin 1\npswpout 2"):
            self.assertEqual(status._activity()["pages_in_since_boot"], 1)
        for value in ("-1", str(2**63)):
            with self.assertRaises(ValueError):
                status._count(value)
        for value in ("nan", "inf", "101", "-1"):
            with patch.object(status, "_read", return_value="some avg10=" + value):
                with self.assertRaises(ValueError):
                    status._psi("cpu")

    def test_budgets(self):
        with status._SLOT:
            self.assertEqual(status.snapshot()["unavailable"]["snapshot"], "busy")
        with patch.object(status, "_collect", return_value=({"x": "z"*5000}, {})):
            self.assertEqual(status.snapshot()["unavailable"]["snapshot"], "oversize")
        with patch.object(status, "_collect", return_value=({}, {})), \
                patch.object(status.time, "monotonic", side_effect=[0, 20]):
            self.assertEqual(status.snapshot()["unavailable"]["snapshot"], "stale")

    def test_cli_local(self):
        from gway_remote.cli.security import register, dispatch
        import argparse
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers(dest="command"), {"watchtower"})
        args = parser.parse_args(["watchtower", "resources", "--json"])
        out = StringIO()
        with patch("os.geteuid", return_value=0), redirect_stdout(out), \
                patch.object(status, "_collect", return_value=({"logical_cpus": 4}, {})):
            dispatch(args, parser)
        report = json.loads(out.getvalue())
        self.assertEqual(report["metrics"]["logical_cpus"], 4)
        self.assertIn("CPUs 4", status.display(report))
