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
