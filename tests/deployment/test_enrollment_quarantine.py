"""Isolated rehearsals for explicit quarantine. No production paths."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import enrollment_package as package
from gway_remote import enrollment_quarantine as quarantine

ROOT = Path(__file__).resolve().parents[2]
OLD = "8463712ebeb3b2ba366a5848fe2164755944c505"


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.live = self.root / "gway_remote"
        self.source = self.root / "source"
        self.source.mkdir()
        self.owner = os.getuid()
        for name in ("module", "second", "third", "last"):
            (self.source / (name + ".py")).write_bytes(b"baseline")
        shutil.copytree(self.source, self.live)
        for override in (patch.object(package, "BASELINE", package.digest(package.inventory(self.source))),
                         patch.object(quarantine, "APPROVED", {})):
            override.start()
            self.addCleanup(override.stop)
        (self.source / "module.py").write_bytes(b"replacement")
        self.populate()

    def populate(self):
        cache = self.live / "__pycache__"
        cache.mkdir()
        for p in sorted(self.live.glob("*.py"))[:4]:
            entry = cache / (p.stem + ".cpython-310.pyc")
            entry.write_bytes(b"untrusted")
            entry.chmod(0o664)
        for key in ("simulator_network.py", "simulator_runner.py", "simulator_exit_monitor.py"):
            self.rejected = self.live / key
            self.rejected.write_bytes(b"untrusted")
            self.rejected.chmod(0o664)

    def token(self):
        return quarantine.ticket(self.source, self.live, self.owner)

    def test_sealed_recovery_and_exact_replacement(self):
        original = self.live.stat().st_ino
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        saved = quarantine.exchange(self.source, self.live, self.token(), self.owner)
        self.assertEqual(saved.stat().st_ino, original)
        self.assertEqual(saved.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(package.inventory(self.live), package.inventory(self.source))
        self.assertFalse((self.live / "__pycache__").exists())
        manifest = json.loads((saved.parent / "manifest.json").read_bytes())
        self.assertEqual(len(list(saved.parent.glob("*.bin"))), 7)
        for key, metadata in manifest.items():
            entry = saved / key
            self.assertEqual(entry.stat().st_mode, metadata[2])
            self.assertEqual(entry.stat().st_uid, metadata[3])
            if entry.is_file():
                self.assertEqual(hashlib.sha256(entry.read_bytes()).hexdigest(), metadata[-1])
                if entry.stat().st_mode & 0o020:
                    copy = saved.parent / (hashlib.sha256(key.encode()).hexdigest() + ".bin")
                    self.assertEqual(copy.read_bytes(), entry.read_bytes())
                    self.assertEqual(copy.stat().st_mode & 0o777, 0o600)

    def test_inspection_matching_old_atime_is_not_content_drift(self):
        self.rejected.write_bytes(b"reviewed")
        os.utime(self.rejected, (1, 2))
        key = self.rejected.name
        with patch.dict(package.RETIRED, {key: hashlib.sha256(b"reviewed").hexdigest()}):
            self.assertEqual(package._rejected_kind(self.live, Path(key), self.owner, {}), "retired_match")
        self.assertEqual(self.rejected.stat().st_atime, 1)

    def test_writer_and_drift_prevent_exchange(self):
        token = self.token()
        with self.rejected.open("ab"), self.assertRaises(OSError):
            self.token()
        self.rejected.write_bytes(b"drift")
        with self.assertRaises(RuntimeError):
            quarantine.exchange(self.source, self.live, token, self.owner)
        self.assertFalse(list(self.root.glob(".enrollment-quarantine-*")))

    def test_foreign_path_or_changed_core_refused(self):
        unknown = self.live / "private"
        unknown.mkdir()
        with self.assertRaises(RuntimeError):
            self.token()
        unknown.rmdir()
        unknown.symlink_to(self.rejected)
        with self.assertRaises(RuntimeError):
            self.token()
        unknown.unlink()
        (self.live / "module.py").write_bytes(b"drift")
        with self.assertRaises(RuntimeError):
            self.token()

    def test_archive_failure_precedes_swap(self):
        with patch.object(quarantine, "_save", side_effect=OSError), self.assertRaises(OSError):
            quarantine.exchange(self.source, self.live, self.token(), self.owner)
        self.assertTrue(self.rejected.exists())

    def test_historical_tree(self):
        if subprocess.run(["git", "cat-file", "-e", OLD], cwd=ROOT, capture_output=True).returncode:
            self.skipTest("full history required")
        self.doCleanups()
        with tempfile.TemporaryDirectory() as tmp:
            self.root = Path(tmp).resolve()
            self.live = self.root / "gway_remote"
            self.source = ROOT / "gway_remote"
            archive = subprocess.check_output(["git", "archive", OLD, "gway_remote"], cwd=ROOT)
            subprocess.run(["tar", "-xf", "-"], cwd=self.root, input=archive, check=True)
            for rev, name in (("b3860cc4", "android_rc_precreate"), ("1309d10d", "github_read_mcp"),
                              ("98b391df", "github_workflows_mcp")):
                (self.live / (name + ".py")).write_bytes(subprocess.check_output(
                    ["git", "show", f"{rev}^:gway_remote/{name}.py"], cwd=ROOT))
            self.populate()
            saved = quarantine.exchange(self.source, self.live, self.token(), self.owner)
            self.assertTrue((saved / self.rejected.name).exists())
            self.assertEqual(package.inventory(self.live), package.inventory(self.source))
