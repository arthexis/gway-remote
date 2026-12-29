"""Exercise the real package switch against disposable Git and release trees."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


class LiveReceiverTests(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().parents[2] / "scripts/install-package-archive.py"
        self.api = runpy.run_path(str(script))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.package = self.source / "gway_remote"
        self.package.mkdir(parents=True)
        self.git("init", "-q")
        for name in ("node_exec_worker.py", "__main__.py"):
            (self.package / name).write_text("pass\n")
        self.commit(1)
        self.previous = self.install()["sha256"]
        self.gate = Mock()
        self.gate.journal = self.root / ".executor-update.json"
        self.gate.call.return_value = {"frozen": False}
        self.link = self.root / "gway_remote"

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.source), *args], check=True)

    def commit(self, epoch):
        (self.package / "__init__.py").write_text(f"LIVE_PACKAGE_COMPATIBILITY = {epoch}\n")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "release")
        artifacts = self.api["artifacts"]
        revision, archive = artifacts.committed_archive(self.source)
        return ("gway-004", revision, artifacts.sha256(archive), getattr(self, "previous", ""))

    def install(self, pin=None):
        with patch("os.uname", return_value=Mock(nodename="gway-004")):
            return self.api["install"](self.source, self.root, expected_uid=os.geteuid(),
                                       gate=self.gate if pin else None, live_update=pin)

    def test_compatible_switch_is_repeatable_without_drain(self):
        (self.package / "node_exec_worker.py").write_text("version = 2\n")
        pin = self.commit(1)
        old = self.link.resolve()
        self.assertEqual(self.install(pin), {"changed": True, "sha256": pin[2]})
        self.assertFalse(self.install(pin)["changed"])
        self.assertTrue(old.is_dir())
        self.gate.begin.assert_not_called()
        self.assertEqual(self.gate.verify.call_count, 2)

    def test_incompatible_and_stale_fail_before_freeze(self):
        pin = self.commit(2)
        old = self.link.resolve()
        with self.assertRaises(RuntimeError):
            self.install(pin)
        for index, bad in enumerate(("gway-005", "a" * 40, "0" * 64, "f" * 64)):
            with self.assertRaises((ValueError, RuntimeError)):
                self.install((*pin[:index], bad, *pin[index + 1:]))
        self.assertEqual(self.link.resolve(), old)
        self.gate.begin.assert_not_called()
        self.assertFalse(self.gate.journal.exists())

    def test_failed_verification_restores_previous_package(self):
        (self.package / "node_exec_worker.py").write_text("version = 3\n")
        pin = self.commit(1)
        old = self.link.resolve()
        self.gate.verify.side_effect = [RuntimeError("probe failed"), None]
        with self.assertRaisesRegex(RuntimeError, "probe failed"):
            self.install(pin)
        self.assertEqual(self.link.resolve(), old)
        self.assertEqual(self.gate.verify.call_count, 2)

    def test_executor_cannot_enter_its_own_drain(self):
        unit = "0::/user.slice/gway-exec-" + "a" * 32 + ".service/subgroup\n"
        with patch.object(Path, "read_text", return_value=unit):
            with self.assertRaisesRegex(RuntimeError, "independent maintenance"):
                self.api["refuse_self_drain"]()
