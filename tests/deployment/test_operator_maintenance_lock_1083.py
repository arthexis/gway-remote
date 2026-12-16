"""Test actual shell admission with only disposable executables and state."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class OperatorDeploymentAdmissionTests(unittest.TestCase):
    def test_all_paths_block_on_existing_operator_lock(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            state = home / ".local/state/gway-remote"
            state.mkdir(parents=True, mode=0o700)
            lock = state / "deploy.lock"
            lock.touch(mode=0o600)
            marker = home / "unexpected-effects"
            ansible = bin_dir / "ansible-playbook"
            ansible.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo "ansible-playbook [core 2.19.0]"; exit 0; fi\ntouch "$EFFECTS_MARKER"; exit 97\n')
            ansible.chmod(0o700)
            env = {**os.environ, "HOME":str(home), "PATH":str(bin_dir)+":"+os.environ["PATH"],
                   "EFFECTS_MARKER":str(marker)}
            with lock.open("r+") as stream:
                inode = os.fstat(stream.fileno()).st_ino
                fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
                for args in ([], ["--stage-release"], ["--check"]):
                    with self.subTest(args=args):
                        p = subprocess.run(["sh",str(ROOT/"deploy.sh"),*args],
                            env=env,capture_output=True,text=True,timeout=10)
                        self.assertEqual(p.returncode,3,p.stderr)
                        self.assertIn("already running",p.stderr)
                        self.assertFalse(marker.exists())
                self.assertEqual(lock.stat().st_ino,inode)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
