"""Hermetic handoff tests, including a real legacy package tree."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.module = runpy.run_path(str(SCRIPTS / "receiver-maintenance.py"))
        self.env = self.module["work"].__globals__
        self.env.update(ROOT=self.root, STATE=self.state)
        self.request = "1" * 32
        self.record = dict(node="gway-004", request=self.request, account="arthe",
                           revision="a" * 40, previous="b" * 64, target="c" * 64,
                           origin="/user.slice/gway-exec-" + self.request + ".service")
        self.path = self.state / (self.request + ".json")

    def read(self):
        return json.loads(self.path.read_bytes())

    def test_lost_launch_ack_preserves_original_and_prevents_second_launch(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("launch", 10)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.module["submit"](self.record)
            self.assertEqual(self.read()["state"], "accepted")
            self.assertEqual(self.module["submit"](self.record), self.read())
            with self.assertRaises(RuntimeError):
                self.module["submit"](dict(self.record, request="2" * 32))
            with self.assertRaises(RuntimeError):
                self.module["submit"](dict(self.record, revision="f" * 40))
            run.assert_called_once()
            args = run.call_args.args[0]
            self.assertIn("--collect", args)
            self.assertIn("--no-block", args)
            self.assertIn("--property=Restart=no", args)

    def test_unit_collection_independent_of_durable_receipt(self):
        self.module["durable"](self.path, dict(self.record, state="verified"))
        before = self.path.read_bytes()
        with patch.object(subprocess, "check_output", side_effect=["loaded", "not-found"]):
            self.assertEqual(self.module["status"](self.request)["unit_load_state"], "loaded")
            final = self.module["status"](self.request)
        self.assertEqual(final["unit_load_state"], "not-found")
        self.assertEqual(final["state"], "verified")
        self.assertEqual(before, self.path.read_bytes())

    def test_wait_for_return_and_cgroup_removal(self):
        self.env.update(job_status=Mock(side_effect=["waiting", "returned", "returned"]),
                        retired=Mock(side_effect=[False, True]))
        with patch("time.sleep") as sleep:
            self.module["wait_for_return"](self.record)
            self.assertEqual(sleep.call_count, 2)

    def test_origin_failure_and_worker_reentry(self):
        self.module["durable"](self.path, dict(self.record, state="accepted"))
        self.env.update(trusted_source=Mock(), job_status=Mock(return_value="missing"),
                        activate=Mock())
        with patch("runpy.run_path", return_value={}):
            with self.assertRaises(RuntimeError):
                self.module["work"](self.request)
            self.assertEqual(self.read()["state"], "inspection_required")
            with self.assertRaises(RuntimeError):
                self.module["work"](self.request)
        self.env["activate"].assert_not_called()

    def test_terminal_receipt_prevents_worker_reentry(self):
        self.module["durable"](self.path, dict(self.record, state="accepted"))
        self.env.update(trusted_source=Mock(), wait_for_return=Mock(),
                        activate=Mock(return_value={"sha256": self.record["target"], "changed": True}))
        with patch("runpy.run_path", return_value={}):
            self.module["work"](self.request)
            self.assertEqual(self.read()["state"], "verified")
            with self.assertRaises(RuntimeError):
                self.module["work"](self.request)
        self.env["activate"].assert_called_once()

    def test_lock_contention_prevents_install(self):
        installer = Mock()
        api = {"ExecutorGate": Mock(), "package_installation_lock": Mock(side_effect=BlockingIOError),
               "install": installer}
        with self.assertRaises(BlockingIOError):
            self.module["activate"](self.record, api)
        installer.assert_not_called()

    def test_legacy_transition_and_rollback(self):
        api = runpy.run_path(str(SCRIPTS / "install-package-archive.py"))
        source = self.root / "repo"
        pkg = source / "gway_remote"
        pkg.mkdir(parents=True)
        def git(*args):
            subprocess.run(["git", "-C", str(source), *args], check=True)

        git("init", "-q")
        for name in ("__init__.py", "__main__.py", "node_exec_worker.py"):
            (pkg / name).write_text("pass\n")
        def commit():
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "fixture")
        commit()
        api["install"](source, self.root, expected_uid=os.geteuid())
        pointer = self.root / "gway_remote"
        old = pointer.resolve()
        self.assertIsNone(api["live_package_epoch"](old))
        (pkg / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 2\n")
        commit()
        gate = Mock()
        gate.journal = self.root / ".executor-update.json"
        gate.verify.side_effect = [RuntimeError("import failed"), None]
        def install():
            return api["install"](source, self.root, expected_uid=os.geteuid(), gate=gate,
                                  maintenance_transition=True)
        with self.assertRaisesRegex(RuntimeError, "import failed"):
            install()
        self.assertEqual(pointer.resolve(), old)
        gate.thaw.assert_called_once()
        gate.verify.side_effect = None
        self.assertTrue(install()["changed"])
        self.assertEqual(api["live_package_epoch"](pointer.resolve()), 2)
        self.assertEqual(gate.begin.call_count, 2)
