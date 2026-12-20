"""Public sound promotion participates in the owner deployment transaction."""
import fcntl
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[1] / "scripts/gway-promote-sound"
loader = importlib.machinery.SourceFileLoader("retention_promoter", str(HELPER))
spec = importlib.util.spec_from_loader(loader.name, loader)
promoter = importlib.util.module_from_spec(spec)
loader.exec_module(promoter)


@unittest.skipIf(os.geteuid() == 0, "requires a non-root owner")
class PublicSoundRetentionLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.uid = os.geteuid()
        self.lock = self.home.joinpath(*promoter.LOCK_STATE, "deploy.lock")
        self.lock.parent.mkdir(parents=True)
        self.lock.touch(mode=0o600)

    def test_existing_owner_lock_blocks_promotion_then_retries(self):
        with self.lock.open("rb") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(promoter, "LOCK_WAIT", 0.01):
                with self.assertRaisesRegex(ValueError, "pruning in progress"):
                    with promoter.owner_deployment_lock(self.uid, self.home):
                        self.fail("promotion must not enter while prune holds the lock")
        with promoter.owner_deployment_lock(self.uid, self.home):
            with self.lock.open("rb") as fd:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_absent_or_unsafe_lock_is_never_created_or_replaced(self):
        self.lock.unlink()
        with self.assertRaises(OSError):
            with promoter.owner_deployment_lock(self.uid, self.home):
                self.fail("missing lock must block")
        self.assertFalse(self.lock.exists())
        other = self.home / "other"
        other.write_text("unchanged")
        self.lock.symlink_to(other)
        with self.assertRaises(OSError):
            with promoter.owner_deployment_lock(self.uid, self.home):
                self.fail("symlink lock must block")
        self.assertEqual(other.read_text(), "unchanged")

    def test_main_holds_lock_through_entire_privileged_operation(self):
        def check(action):
            self.assertEqual(action, "promote:" + "a" * 40)
            with self.lock.open("rb") as fd:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(promoter.os, "geteuid", return_value=0), \
                patch.object(promoter, "calling_owner", return_value=(self.uid, self.home)), \
                patch.object(promoter, "operate", side_effect=check) as operation:
            promoter.main(["gway-promote-sound", "promote:" + "a" * 40])
            operation.assert_called_once()


if __name__ == "__main__":
    unittest.main()
