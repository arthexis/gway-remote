"""One-shot supervisor integration using disposable Linux releases and broker state."""
from contextlib import contextmanager, nullcontext, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
import errno
import hmac
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import signal
import sys
import unittest
from unittest.mock import patch
import venv

ROOT = Path(__file__).resolve().parents[2]
RID = "b" * 32


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux supervisor")
class SupervisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from deploy.abb import arthexis_supervisor
        cls.api = arthexis_supervisor
        cls.content = arthexis_supervisor.content
        cls.fixture = runpy.run_path(str(Path(__file__).with_name(
            "test_arthexis_content.py")))["InstalledContentTests"]

    def setUp(self):
        lab = self.lab = self.fixture()
        lab.module = self.content
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.path = lab.root / "journal"
        self.path.mkdir(mode=0o700)
        self.fd = os.open(self.path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOATIME)
        self.addCleanup(os.close, self.fd)
        self.key = secrets.token_bytes(32)
        self.session = self.new()
        self.end = self.path / (RID + ".completion")

    def new(self):
        return self.api.Supervisor(self.lab.e, self.fd, self.key)

    def ready(self, **changes):
        self.session.begin_new()
        self.lab.install_files()
        self.session.capture_new()
        self.lab.finish(**changes)

    def denied(self):
        self.assertEqual(self.session.observe(), "unknown")
        self.assertEqual(self.new().observe(), "unknown")
        with self.assertRaises(ValueError):
            self.new().begin_new()

    def test_authentic_receipt_and_live_observation(self):
        self.ready(mutated=None)
        self.session.finish()
        row = json.loads(self.end.read_bytes())
        payload = row["payload"]
        self.assertEqual(payload["binding"], self.lab.pin.fields())
        self.assertEqual(payload["receipt_sha256"], self.content.sha(self.lab.request.read_bytes()))
        self.assertEqual(row["hmac_sha256"], hmac.digest(
            self.key, self.content.canonical(payload), "sha256").hex())
        self.assertNotIn(self.session._witness.hex(), self.end.read_text())
        self.assertEqual(self.session.observe(), "match")
        self.assertEqual(self.new().observe(), "unknown")
        self.assertEqual(self.session.observe(), "match")

    def test_no_retrospective_capture(self):
        self.lab.capture()
        self.lab.finish()
        with self.assertRaises(ValueError):
            self.session.finish()
        self.assertFalse(self.end.exists())
        self.assertFalse((self.lab.store / (RID + ".seal")).exists())

    def test_unverified_receipt(self):
        self.ready(health=None)
        with self.assertRaises(ValueError):
            self.session.finish()
        self.assertFalse(self.end.exists())
        self.denied()

    def test_no_witness_after_finalize_exception(self):
        self.ready()
        original = self.content.Evidence.finalize

        def interrupted(evidence):
            original(evidence)
            raise OSError(errno.EIO, "lost return")

        with patch.object(self.content.Evidence, "finalize", interrupted), self.assertRaises(OSError):
            self.session.finish()
        self.assertFalse(self.end.exists())
        self.denied()

    def test_lost_or_replaced_journal(self):
        self.ready()
        self.session.finish()
        raw = self.end.read_bytes()
        self.end.unlink()
        self.assertEqual(self.session.observe(), "unknown")
        self.lab.put(self.end, raw, 0o400)
        self.denied()

    def test_bad_authentication(self):
        self.ready()
        self.session.finish()
        row = json.loads(self.end.read_bytes())
        row["hmac_sha256"] = "0" * 64
        self.end.chmod(0o600)
        self.lab.put(self.end, self.content.canonical(row))
        self.denied()

    def test_receipt_drift_quarantines_even_after_restore(self):
        self.ready()
        self.session.finish()
        original = self.lab.status.read_bytes()
        self.lab.put(self.lab.status, original + b" ")
        self.assertEqual(self.session.observe(), "unknown")
        self.lab.put(self.lab.status, original)
        self.denied()

    def test_private_independent_store(self):
        with self.assertRaises(ValueError):
            self.api.Supervisor(self.lab.e, self.lab.e.store, self.key)
        self.path.chmod(0o755)
        with self.assertRaises(ValueError):
            self.new()

    def test_ambiguous_sync(self):
        self.ready()
        sync = os.fsync

        def fail(fd):
            sync(fd)
            if fd == self.fd and self.end.exists() and not self.end.with_suffix(".completion.pending").exists():
                raise OSError(errno.EIO, "ambiguous")

        with patch.object(os, "fsync", fail), self.assertRaises(OSError):
            self.session.finish()
        self.assertTrue(self.end.exists())
        self.denied()

    def child(self, fn, expected):
        pid = os.fork()
        if not pid:
            try:
                fn()
            except BaseException:
                os._exit(1)
            os._exit(0)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), expected)

    def test_killed_after_durable_completion(self):
        def run():
            self.session = self.new()
            self.ready()
            publish = self.content.publish

            def stop(fd, name, data):
                publish(fd, name, data)
                if name.endswith(".completion"):
                    os.kill(os.getpid(), signal.SIGKILL)

            with patch.object(self.content, "publish", stop):
                self.session.finish()

        self.child(run, -signal.SIGKILL)
        self.assertTrue(self.end.exists())
        self.denied()

    def test_child_cannot_resume_and_cli_receives_sealed_fd_three(self):
        self.ready()
        self.session.finish()

        def check(fd):
            self.assertEqual(self.session.observe(), "unknown")
            e = self.lab.e
            descriptors = {name: os.dup(getattr(e, name))
                           for name in ("releases", "broker", "locks", "store")}
            local = replace(e, **descriptors)
            os.dup2(fd, 3)
            with self.assertRaises(OSError):
                os.write(3, b"x")
            output = io.StringIO()
            pin = e.pin
            with patch.object(self.content, "installed", return_value=nullcontext(local)), redirect_stdout(output):
                code = self.content.main(["observe", "--revision", pin.revision,
                                          "--recipe-revision", pin.recipe_revision,
                                          "--request-id", RID, "--declaration-sha256", pin.declaration_sha256])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["result"], "match")
        handoff = self.api._handoff

        @contextmanager
        def verify(fd_bytes):
            with handoff(fd_bytes) as fd:
                self.child(lambda: check(fd), 0)
                yield fd

        with patch.object(self.api, "_handoff", verify):
            self.assertEqual(self.session.observe(), "match")

    def test_disposable_copy_only_venv(self):
        self.session.begin_new()
        lab = self.lab
        root = lab.release / "source/.venv"
        venv.EnvBuilder(symlinks=False, with_pip=False).create(root)
        alias = root / "lib64"
        if alias.is_symlink():
            self.assertEqual(os.readlink(alias), "lib")
            alias.unlink()  # Only this fresh disposable build, before measurement.
        # Hosted Python can copy writable tool-cache modes. Harden only the
        # disposable build after excluding aliases to the host interpreter.
        entries = [lab.release, root.parent, root, *root.rglob("*")]
        for path in entries:
            self.assertFalse(path.is_symlink())
            self.assertEqual(path.stat().st_uid, os.getuid())
            if not path.is_dir():
                self.assertTrue(path.is_file())
                self.assertEqual(path.stat().st_nlink, 1)
        interpreter = root / "bin/python"
        self.assertEqual(interpreter.read_bytes(), Path(sys._base_executable).read_bytes())
        for path in entries:
            path.chmod(path.stat().st_mode & 0o755)
        lab.put(lab.bridge, b"fixture", 0o755)
        lab.put(next((root / "lib").glob("python*/site-packages")) / "fixture.py", b"# lab")
        lab.put(lab.release / ".complete", (lab.pin.revision + "\n").encode())
        self.session.capture_new()
        lab.finish()
        self.session.finish()
        self.assertEqual(self.session.observe(), "match")
        (root / "lib64").symlink_to("lib")
        self.denied()

    def test_real_broker_terminal_publication(self):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from gway_remote import mcp_deployment_broker as broker

        lab = self.lab
        pending = json.loads(lab.pending.read_bytes())
        pending.update(binding=dict(cgroup="lab", boot="lab", namespace="lab"), mutated=None)
        lab.put(lab.pending, pending)
        self.session.begin_new()
        lab.install_files()
        self.session.capture_new()
        now = datetime.now(timezone.utc).isoformat()
        pending.update(phase="verifying", verification_at=now, outcome_at=now,
                       outcome=dict(state="succeeded", exit_code=0, health=True, mutated=True,
                                    verification_at=now, observed_at=now, installed_revision=lab.pin.revision))
        lab.put(lab.pending, pending)
        lock = broker._provider_lock(lab.state)
        try:
            with patch.object(broker, "_cleanup_evidence", side_effect=[False, True]):
                self.assertFalse(broker._finalize_pending(lab.state, "arthexis"))
                self.assertFalse(lab.status.exists())
                self.assertTrue(broker._finalize_pending(lab.state, "arthexis"))
        finally:
            os.close(lock)
        self.assertEqual(lab.status.read_bytes(), lab.request.read_bytes())
        self.session.finish()
        self.assertEqual(self.session.observe(), "match")

    def test_interrupted_before_finalize_is_not_resumable(self):
        self.ready()
        with self.assertRaises(ValueError):
            self.new().finish()
        with self.assertRaises(ValueError):
            self.new().begin_new()
        self.assertFalse(self.end.exists())

    def test_pending_during_completion(self):
        self.ready()
        publish = self.content.publish

        def pending(fd, name, data):
            publish(fd, name, data)
            if name.endswith(".completion"):
                self.lab.put(self.lab.pending, b"{}")

        with patch.object(self.content, "publish", pending), self.assertRaises(ValueError):
            self.session.finish()
        self.lab.pending.unlink()
        self.denied()
