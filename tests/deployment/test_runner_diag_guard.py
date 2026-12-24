import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("runner_diag_guard", ROOT / "scripts/runner-diag-guard.py")
guard = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = guard
spec.loader.exec_module(guard)


class RunnerDiagGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.now = 1777060000
        self.notes = []
        self.used = 0
        self.open = set()
        self.guard = guard.Guard(self.path, notify=self.notes.append,
            clock=lambda: self.now, open_inodes=lambda: self.open,
            require_mount=lambda _: True, used=lambda: self.used)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.guard.close)

    def page(self, kind, second, data):
        path = self.path / f"{kind}_20261224-1200{second:02d}-utc.log"
        path.write_bytes(data)
        os.utime(path, (self.now - 10, self.now - 10))
        return path

    def test_unmounted_disk_is_rejected(self):
        with self.assertRaises(RuntimeError):
            guard.Guard(self.path, notify=self.notes.append)
        self.assertFalse(self.notes)

    def test_only_fixed_fault_notification_and_no_reread(self):
        file = self.page("Runner", 1, b"[2026-12-24 12:00:00Z INFO Runner] routine\n")
        self.guard.scan()
        self.assertEqual(self.notes, [])
        with file.open("ab") as out:
            out.write(b"[2026-12-24 12:00:00Z ERR")
        self.guard.scan()
        self.assertEqual(self.notes, [])
        with file.open("ab") as out:
            out.write(b"  Runner] SECRET_TOKEN abcdef\n")
        self.guard.scan()
        self.guard.scan()
        self.assertEqual(self.notes, ["runner_diagnostics runner_error"])
        self.assertNotIn("SECRET", repr(self.notes))
        self.assertTrue(file.exists())

    def test_large_and_split_lines_cannot_inject_faults_in_body(self):
        pos = guard.Position()
        self.assertEqual(guard.classify_chunk(pos, b"ordinary " + b"x"*4096), [])
        self.assertEqual(guard.classify_chunk(pos, b"[2026-12-24 12:00:00Z ERR  fake] secret\n"), [])
        self.assertEqual(guard.classify_chunk(pos, b"[2026-12-24 12:00:00Z CRIT host] urgent\n"), ["critical"])
        self.assertLessEqual(len(pos.prefix), guard.PREFIX)

    def test_pressure_only_discards_closed_recognized_old_pages(self):
        old = self.page("Worker", 1, b"old\n")
        opened = self.page("Worker", 2, b"active\n")
        newest = self.page("Worker", 3, b"current\n")
        listener = self.page("Runner", 1, b"listener\n")
        unrecognized = self.path / "SelfUpdate-20261224.log"
        unrecognized.write_text("preserve")
        link = self.path / "Worker_20261224-120000-utc.log"
        link.symlink_to(unrecognized)
        self.open.add(guard.Guard.key(opened.stat()))
        self.used = guard.HIGH
        self.guard.scan()
        self.assertFalse(old.exists())
        for p in (opened, newest, listener, unrecognized, link):
            self.assertTrue(p.exists())
        self.assertIn("runner_diagnostics pressure_no_safe_closed_page", self.notes)

    def test_open_fd_inspection_failure_prevents_deletion(self):
        old = self.page("Worker", 1, b"old\n")
        self.page("Worker", 2, b"current\n")
        self.guard.open_inodes = lambda: (_ for _ in ()).throw(PermissionError())
        self.used = guard.HIGH
        self.guard.scan()
        self.assertTrue(old.exists())
        self.assertIn("runner_diagnostics open_file_evidence_unavailable", self.notes)

    def test_no_pruning_at_normal_volume_and_retains_hardlinks(self):
        old = self.page("Runner", 1, b"old\n")
        self.page("Runner", 2, b"current\n")
        self.guard.scan()
        self.assertTrue(old.exists())
        alias = self.path / "outside-pattern"
        os.link(old, alias)
        self.used = guard.HIGH
        self.guard.scan()
        self.assertTrue(old.exists())
        self.assertTrue(alias.exists())

    def test_unit_contract_preserves_old_on_disk_directory(self):
        d = ROOT / "deploy/runner-diagnostics"
        mount = (d / r"home-arthe-actions\x2drunner-_diag.mount").read_text()
        self.assertIn("size=128M", mount)
        self.assertIn("Type=tmpfs", mount)
        self.assertIn("ConditionHost=gway-001", mount)
        dropin = (d / "90-gway-ram-diagnostics.conf").read_text()
        for var in ("RUNNER_LOGSIZE=4", "WORKER_LOGSIZE=4", "RUNNER_LOGRETENTION=1", "WORKER_LOGRETENTION=1"):
            self.assertIn(var, dropin)


if __name__ == "__main__":
    unittest.main()
