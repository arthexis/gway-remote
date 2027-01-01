"""Read-only cutover receipt checks using synthetic files, never the ABB host."""
import ast
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DiagnosticTest(unittest.TestCase):
    def setUp(self):
        # This exact script is sent via the existing fixed observation workflow.
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        function = next(node for node in parsed.body if isinstance(node, ast.FunctionDef)
                        and node.name == "read_diagnostic")
        namespace = dict(json=json, os=os, re=re, stat=stat)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<diagnostic>", "exec"), namespace)
        self.read = namespace["read_diagnostic"]

    def test_transition_milestones_report_partial_progress_and_refuse_redirects(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        function = next(node for node in parsed.body if isinstance(node, ast.FunctionDef)
                        and node.name == "transition_milestones")
        namespace = dict(stat=stat)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<milestones>", "exec"), namespace)
        read = namespace["transition_milestones"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            uid = os.getuid()
            def observe():
                return read(root, root_uid=uid, app_uid=uid)
            assert observe()["reserved"] is False
            attempt = root / "transition-v4"
            custody = attempt / "custody"
            work = custody / "pre-4.0"
            verified = work / "verified"
            for path in (attempt, custody, work, verified):
                path.mkdir(mode=0o700)
            for path in (attempt / "before.sqlite", work / "before.sha256",
                         work / "baseline.sqlite", verified / "archive.sqlite",
                         verified / "manifest.json"):
                path.write_text("private fixture content")
                path.chmod(0o600)
            observed = observe()
            assert observed["inventory"] and observed["baseline"] and observed["before_image"]
            assert not observed["candidate"] and not observed["prepared_receipt"]
            assert "private fixture" not in json.dumps(observed)
            (verified / "candidate.sqlite").symlink_to(work / "baseline.sqlite")
            assert observe() == {"state": "unavailable"}
            (verified / "candidate.sqlite").unlink()
            verified.chmod(0o755)
            assert observe() == {"state": "unavailable"}

    def test_only_exact_private_fixed_record_is_returned(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "diagnostic"
            assert self.read(path, owner=os.getuid()) is None
            good = {"schema": 1, "revision": "a" * 40, "reason": "writer_units_active"}
            path.write_text(json.dumps(good))
            path.chmod(0o600)
            assert self.read(path, owner=os.getuid()) == ("a" * 40, "writer_units_active")
            assert self.read(path, owner=os.getuid() + 1) == "unavailable"
            path.chmod(0o644)
            assert self.read(path, owner=os.getuid()) == "unavailable"
            path.chmod(0o600)
            for bad in ({**good, "reason": "unreviewed"}, {**good, "extra": "not-exported"},
                        {**good, "revision": "x" * 40}, {**good, "reason": []}):
                path.write_text(json.dumps(bad))
                assert self.read(path, owner=os.getuid()) == "unavailable"
            path.write_text("a" * 4097)
            assert self.read(path, owner=os.getuid()) == "unavailable"
            path.unlink()
            target = Path(work) / "other"
            target.write_text(json.dumps(good))
            target.chmod(0o600)
            path.symlink_to(target)
            assert self.read(path, owner=os.getuid()) == "unavailable"


if __name__ == "__main__":
    unittest.main()
