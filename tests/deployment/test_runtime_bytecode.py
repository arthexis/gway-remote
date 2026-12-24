"""Exercise direct runtime import flags without contacting a service or device."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RuntimeBytecodeTests(unittest.TestCase):
    def test_direct_import_commands_disable_writes(self):
        abb = (ROOT / "ansible/playbooks/watchtower-abb-csms-read.yml").read_text()
        calls = [line for line in abb.splitlines() if "argv:" in line and "abb_probe" in line]
        self.assertEqual(len(calls), 2)
        for line in calls:
            self.assertIn("gway-mcp-gateway, --, /usr/bin/python3, -I, -B, -c,", line)
        routing = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        self.assertIn('exec python3 -I -B - "$sha" "$mode"', routing)
        self.assertEqual(routing.count('/usr/bin/python3 -I -B - {sha}'), 2)
        self.assertIn('/usr/bin/python3 -I -B - "$sha"', routing)
        lcd = (ROOT / "deploy/systemd/user/gway-fleet-lcd.service").read_text()
        self.assertIn("ExecStart=/usr/bin/python3 -B -m gway_remote.fleet_lcd_notifications", lcd)

    def test_writable_release_stays_identical_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "gway_remote"
            package.mkdir()
            for name in ("__init__.py", "node_exec_contract.py"):
                shutil.copyfile(ROOT / "gway_remote" / name, package / name)

            def snapshot():
                return {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest()
                        if p.is_file() else None for p in root.rglob("*")}

            before = snapshot()
            for isolated in (True, False):
                for missing in (False, True):
                    with self.subTest(isolated=isolated, missing=missing):
                        argv = ["/usr/bin/python3", "-B"]
                        code = "import sys; "
                        if isolated:
                            argv.append("-I")
                            code += "sys.path.insert(0, sys.argv[1]); "
                        code += "from gway_remote.node_exec_contract import SCHEMA_VERSION"
                        if missing:
                            code += "; import gway_remote.missing_fixture_module"
                        result = subprocess.run(argv + ["-c", code, directory], cwd="/",
                                                env={"PYTHONPATH": directory}, timeout=10,
                                                capture_output=True, text=True)
                        if missing:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn("gway_remote.missing_fixture_module", result.stderr)
                        else:
                            self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(snapshot(), before)
