"""Real local contention and synthetic canary admission; no real nodes."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import yaml
from gway_remote import canary_deploy as gate

ROOT = Path(__file__).resolve().parents[2]


class QueueTests(unittest.TestCase):
    def test_mutating_workflows(self):
        for name in ("deploy-backend", "appliance-deploy", "remote", "gway-box-timer-deploy",
                     "agentops-status-https-cutover", "aeon-score-deploy", "webos-tv-deploy",
                     "ocpp-simulator-deploy"):
            with self.subTest(name=name):
                wf = yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())
                policy = wf["concurrency"]
                self.assertEqual(policy["queue"], "max")
                self.assertIs(policy["cancel-in-progress"], False)
                self.assertIn("gway-001-deployment", policy["group"])
                if name not in ("remote", "appliance-deploy", "deploy-backend"):
                    scripts = [step.get("run", "") for job in wf["jobs"].values()
                               for step in job["steps"]]
                    self.assertTrue(any("operator_deploy_lock_acquire" in s and
                                        s.index("operator_deploy_lock_acquire") <
                                        s.index("gway_remote/canary_deploy.py") for s in scripts))

    def test_wait_then_exclusive_and_release_after_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "deploy.lock"
            path.touch(mode=0o600)
            with path.open() as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                release = threading.Timer(.15, fcntl.flock, args=(holder, fcntl.LOCK_UN))
                start = time.monotonic()
                release.start()
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    with gate.locked(path):
                        self.assertGreaterEqual(time.monotonic()-start, .1)
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        raise RuntimeError("rollback")
                release.join()
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_timeout_and_unsafe_lock(self):
        self.assertEqual(gate.WAIT_SECONDS, 900)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "deploy.lock"
            with gate.locked(path), patch.object(gate, "WAIT_SECONDS", .05):
                with self.assertRaises(RuntimeError), gate.locked(path):
                    self.fail("entered while busy")
            path.chmod(0o666)
            with self.assertRaises(PermissionError), gate.locked(path):
                self.fail("insecure lock")

    def test_superseded_or_unavailable_revision(self):
        with patch.dict(os.environ, GITHUB_SHA="a"*40), patch.object(
                subprocess, "check_output", side_effect=["a"*40, "b"*40]):
            with self.assertRaisesRegex(RuntimeError, "superseded"):
                gate.revision()
        with patch.object(subprocess, "check_output", side_effect=subprocess.TimeoutExpired("gh", 20)):
            with self.assertRaises(subprocess.TimeoutExpired):
                gate.revision()

    def test_monitor(self):
        sample = dict(epoch=1000, samples=150, missing=0, uv=0, flags=65536,
                      watchdog_s=9, available_kib=600000, temp_mc=65000, gap_ms=2010,
                      io_busy_permille=90)
        gate.check_sample(sample, 1000)
        for key, value in dict(epoch=900, samples=1, missing=1, uv=1, flags=4,
                               watchdog_s=4, available_kib=4096, temp_mc=80000,
                               gap_ms=10000, io_busy_permille=None).items():
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                gate.check_sample({**sample, key:value}, 1000)

    def test_other_nodes_unchanged(self):
        with patch.object(gate, "local", return_value=False), patch.dict(os.environ, RUNNER_NAME="other"), \
                patch.object(gate, "health", side_effect=AssertionError):
            with gate.transaction():
                pass
