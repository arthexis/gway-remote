"""Real Linux descriptors, locks and disposable files. Never touch node paths."""
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
import errno
import signal
import io
from dataclasses import replace
import base64
from datetime import datetime, timedelta, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
REV, RID = "a" * 40, "b" * 32


def stamp():
    return datetime.now(timezone.utc).isoformat()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux descriptor contract")
class InstalledContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "content", ROOT / "deploy/abb/arthexis_content.py")
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def put(self, path, data, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        path.chmod(mode)

    def setUp(self):
        self.witness = None
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.releases, self.state, self.locks, self.store = [
            self.root / k for k in ("releases", "state", "locks", "seals")]
        descriptors = []
        for path in (self.releases, self.state, self.locks, self.store):
            path.mkdir(mode=0o700)
            fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOATIME)
            stack.callback(os.close, fd)
            descriptors.append(fd)
        self.pin = self.module.Binding("lab", REV, "c" * 40, RID, "d" * 64)
        self.e = self.module.Evidence(*descriptors, os.getuid(), self.pin, os.getuid())
        self.lockfiles = [self.locks / "arthexis-main-reconcile.lock",
                          self.locks / "ocpp-abb-1-deploy.lock",
                          self.state / ".managed-provider.lock",
                          self.state / (".request-lock-request-" + RID)]
        for path in self.lockfiles:
            self.put(path, b"")
        self.request = self.state / f"request-{RID}.json"
        self.status = self.state / "status-arthexis.json"
        self.pending = self.state / "pending-cleanup-arthexis.json"
        self.release = self.releases / REV
        self.bridge = self.release / "source/scripts/drive-provider-bridge.py"
        self.dependency = self.release / "source/.venv/lib/python3.12/site-packages/fixture.py"
        early = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        self.running = dict(request_id=RID, application="arthexis", revision=REV,
                            declaration_sha256=self.pin.declaration_sha256, state="running",
                            phase="preflight", started_at=early, worker_at=early)
        self.activation = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        self.put(self.request, self.running)
        self.put(self.pending, dict(self.running, phase="activating", activation_at=self.activation))

    def install_files(self):
        self.put(self.bridge, b"bridge", 0o755)
        self.put(self.dependency, b"dependency")
        self.put(self.release / "source/.venv/bin/python", b"interpreter fixture", 0o755)
        self.put(self.release / ".complete", (REV + "\n").encode())

    def finish(self, **overrides):
        final = dict(self.running, state="succeeded", phase="terminal", installed_revision=REV,
                     activation_at=self.activation, verification_at=stamp(), observed_at=stamp(),
                     outcome_at=stamp(), finished_at=stamp(), health=True,
                     exit_code=0, cleanup_verified=True, mutated=True)
        final.update(overrides)
        self.put(self.request, final)
        self.put(self.status, final)
        self.pending.unlink()

    def capture(self):
        self.e.begin_new()
        self.install_files()
        self.e.capture_new()

    def seal(self):
        self.capture()
        self.finish()
        self.witness = self.e.finalize()

    def test_success_and_strict_read_only(self):
        self.seal()
        files = list(self.root.rglob("*"))

        def snapshot():
            return [(s.st_ino, s.st_ctime_ns, s.st_mtime_ns, s.st_atime_ns, s.st_size)
                    for s in map(Path.lstat, files)]

        original = snapshot()
        real = os.open

        def readonly(path, flags, *args, **kwargs):
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            return real(path, flags, *args, **kwargs)

        with patch.object(os, "open", readonly):
            self.assertEqual(self.e.observe(self.witness), "match")
        self.assertEqual(snapshot(), original)

    def test_launcher_uid_is_sealed_as_optional_receipt_evidence(self):
        self.capture()
        self.finish(launcher_uid=os.geteuid())
        witness = self.e.finalize()
        self.assertEqual(self.e.observe(witness), "match")

    def test_only_bounded_optional_uid_is_accepted(self):
        self.capture()
        self.finish()
        valid = json.loads(self.request.read_bytes())
        self.module.terminal(valid)
        for uid in (True, -1, 2**32 - 1, "1000", None):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                self.module.terminal(dict(valid, launcher_uid=uid))
        with self.assertRaises(ValueError):
            self.module.terminal(dict(valid, launcher_uid=os.geteuid(), unexpected=True))
        with self.assertRaises(ValueError):
            self.module.terminal(dict(valid, launcher_uid=os.geteuid(), cleanup_verified=False))

    def test_corruption_with_intact_marker_and_success(self):
        self.seal()
        for path in (self.bridge, self.dependency):
            original = path.read_bytes()
            path.write_bytes(b"x" * len(original))
            self.assertEqual(self.e.observe(self.witness), "mismatch")
            path.write_bytes(original)
            self.assertEqual(self.e.observe(self.witness), "match")
        self.bridge.chmod(0o700)
        self.assertEqual(self.e.observe(self.witness), "mismatch")

    def test_no_retroactive_or_partial_evidence(self):
        self.install_files()
        with self.assertRaises(ValueError):
            self.e.begin_new()
        self.finish()
        with self.assertRaises(ValueError):
            self.e.capture_new()
        self.assertEqual(self.e.observe(self.witness), "unknown")
        self.assertFalse(list(self.store.iterdir()))

    def test_interrupted_publication_blocks_replay(self):
        self.capture()
        self.finish()
        self.assertEqual(self.e.observe(self.witness), "unknown")
        with patch.object(os, "link", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.e.finalize()
        self.assertEqual(self.e.observe(self.witness), "unknown")
        with self.assertRaises(ValueError):
            self.e.finalize()

    def test_refuse_unverified_cleanup_or_wrong_receipt(self):
        self.capture()
        self.finish(cleanup_verified=False)
        with self.assertRaises(ValueError):
            self.e.finalize()
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_contention_and_missing_lock_do_not_create_files(self):
        self.seal()
        for path in self.lockfiles + [self.state]:
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(self.e.observe(self.witness), "unknown")
            finally:
                os.close(fd)
        self.lockfiles[0].unlink()
        self.assertEqual(self.e.observe(self.witness), "unknown")
        self.assertFalse(self.lockfiles[0].exists())

    def test_pending_and_changed_receipts(self):
        self.seal()
        self.put(self.pending, b"{}")
        self.assertEqual(self.e.observe(self.witness), "unknown")
        self.assertTrue(self.pending.exists())
        self.pending.unlink()
        self.put(self.request, self.request.read_bytes() + b" ")
        self.put(self.status, self.request.read_bytes())
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_reject_unsafe_tree(self):
        self.seal()
        extra = self.bridge.parent / "extra"
        extra.symlink_to(self.dependency)
        self.assertEqual(self.e.observe(self.witness), "unknown")
        extra.unlink()
        os.link(self.dependency, extra)
        self.assertEqual(self.e.observe(self.witness), "unknown")
        extra.unlink()
        os.mkfifo(extra)
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_concurrent_claim_invalidates_snapshot(self):
        self.seal()
        measure = self.module.measure

        def race(*args):
            result = measure(*args)
            self.put(self.state / ("request-" + "e" * 32 + ".json"), b"{}")
            return result

        with patch.object(self.module, "measure", race):
            self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_historical_archive_never_supplies_a_new_seal(self):
        self.seal()
        rid = "1" * 32
        row = dict(json.loads(self.request.read_bytes()), request_id=rid, revision="2" * 40,
                   installed_revision="2" * 40)
        raw = json.dumps(row).encode()
        digest = self.module.sha(raw)
        archive = self.state / f"archive-{rid}.json"
        self.put(archive, dict(digest=digest, consent_sha256="e" * 64, original=base64.b64encode(raw).decode()))
        self.assertEqual(self.e.observe(self.witness), "unknown")
        fields = ("application", "request_id", "revision", "declaration_sha256",
                  "state", "phase", "cleanup_verified", "exit_code", "finished_at")
        stub = dict({k: row[k] for k in fields}, archive_sha256=digest)
        self.put(self.state / f"request-{rid}.json", stub)
        self.assertEqual(self.e.observe(self.witness), "match")
        self.put(archive, dict(digest=digest, consent_sha256="e" * 64, original=base64.b64encode(raw + b" ").decode()))
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_reject_substitution_or_duplicate_success(self):
        self.seal()
        for key, value in (("node", "another"), ("recipe_revision", "f" * 40),
                           ("declaration_sha256", "0" * 64)):
            other = replace(self.e, pin=replace(self.pin, **{key: value}))
            self.assertEqual(other.observe(self.witness), "unknown")
        other = "4" * 32
        self.put(self.state / f"request-{other}.json",
                 dict(json.loads(self.request.read_bytes()), request_id=other))
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_marker_and_malformed_receipts(self):
        self.seal()
        self.put(self.release / ".complete", b"another\n")
        self.assertEqual(self.e.observe(self.witness), "unknown")
        self.put(self.release / ".complete", (REV + "\n").encode())
        raw = self.request.read_bytes()
        self.put(self.request, b'{"state":"succeeded",' + raw[1:])
        self.put(self.status, self.request.read_bytes())
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_observe_entry_point(self):
        self.seal()
        fd = os.memfd_create("lab", os.MFD_ALLOW_SEALING)
        self.addCleanup(os.close, fd)
        os.write(fd, self.witness)
        with self.assertRaises(ValueError):
            self.module.supervisor_witness(fd)
        fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", 1033), 0x000F)
        handoff = self.module.supervisor_witness
        argv = ["observe", "--revision", REV, "--recipe-revision", self.pin.recipe_revision,
                "--request-id", RID, "--declaration-sha256", self.pin.declaration_sha256]
        for expected, code in (("match", 0), ("mismatch", 1), ("unknown", 3)):
            if code == 1:
                self.dependency.write_bytes(b"changed")
            if code == 3:
                self.pending.touch()
            output = io.StringIO()
            with patch.object(self.module, "installed", return_value=nullcontext(self.e)) as local, \
                    patch.object(self.module, "supervisor_witness", lambda: handoff(fd)), \
                    redirect_stdout(output):
                self.assertEqual(self.module.main(argv), code)
            local.assert_called_once_with(replace(self.pin, node="ocpp-abb-1"))
            self.assertEqual(json.loads(output.getvalue()), {
                "schema": "arthexis-installed-content/v1", "result": expected})

    def test_change_between_measurements(self):
        self.seal()
        measure = self.module.measure

        def race(*args):
            initial = measure(*args)
            self.bridge.write_bytes(b"other")
            return initial

        with patch.object(self.module, "measure", race):
            self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_eio_after_visible_seal(self):
        self.publication_fault(".seal")

    def publication_fault(self, suffix, kill=False, after=False):
        self.capture()
        self.finish()
        sync = os.fsync
        target = self.store / (RID + suffix)

        def injected(fd):
            if fd == self.e.store and target.exists() and not target.with_suffix(suffix + ".pending").exists():
                if after:
                    sync(fd)
                if kill:
                    os.kill(os.getpid(), signal.SIGKILL)
                raise OSError(errno.EIO, "injected final directory sync failure")
            sync(fd)

        with patch.object(os, "fsync", injected):
            if kill:
                pid = os.fork()
                if not pid:
                    try:
                        self.e.finalize()
                    finally:
                        os._exit(2)
                self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), -signal.SIGKILL)
            else:
                with self.assertRaises(OSError) as caught:
                    self.e.finalize()
                self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertTrue(target.exists())
        self.assertEqual(self.e.observe(self.witness), "unknown")
        with self.assertRaises(ValueError):
            self.e.finalize()

    def test_pending_during_publication(self):
        self.capture()
        self.finish()
        publish = self.module.publish

        def race(store, name, record):
            publish(store, name, record)
            if name.endswith(".seal"):
                self.put(self.pending, b"{}")

        with patch.object(self.module, "publish", race), self.assertRaises(ValueError):
            self.e.finalize()
        self.pending.unlink()
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_minimal_failed_receipt(self):
        self.seal()
        other = "1" * 32
        self.put(self.state / f"request-{other}.json",
                 dict(application="arthexis", request_id=other, revision="2" * 40,
                      declaration_sha256="3" * 64, state="failed", phase="terminal",
                      cleanup_verified=True, exit_code=1))
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_eio_after_visible_commit(self):
        self.publication_fault(".commit", after=True)

    def test_sigkill_before_seal_sync(self):
        self.publication_fault(".seal", kill=True)

    def test_sigkill_before_commit_sync(self):
        self.publication_fault(".commit", kill=True)

    def test_sigkill_after_commit_sync(self):
        self.publication_fault(".commit", kill=True, after=True)

    def test_no_recovery_from_local_records(self):
        self.seal()
        commit = self.store / (RID + ".commit")
        row = json.loads(commit.read_bytes())
        self.assertEqual(row["witness_sha256"], self.module.sha(self.witness))
        for wrong in (None, b"", b"x" * 32, bytes.fromhex(row["witness_sha256"])):
            self.assertEqual(self.e.observe(wrong), "unknown")
        commit.chmod(0o600)
        commit.write_bytes(commit.read_bytes() + b" ")
        self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_changed_during_commit(self):
        self.capture()
        self.finish()
        publish = self.module.publish
        original = self.request.read_bytes()

        def race(store, name, record):
            publish(store, name, record)
            if name.endswith(".commit"):
                self.put(self.request, original + b" ")
                self.put(self.status, original + b" ")

        with patch.object(self.module, "publish", race), self.assertRaises(ValueError):
            self.witness = self.e.finalize()
        self.put(self.request, original)
        self.put(self.status, original)
        self.assertIsNone(self.witness)
        self.assertEqual(self.e.observe(), "unknown")

    def test_other_success_requires_complete_chronology(self):
        self.seal()
        rid = "1" * 32
        row = dict(json.loads(self.request.read_bytes()), request_id=rid,
                   revision="2" * 40, installed_revision="2" * 40)
        path = self.state / f"request-{rid}.json"
        self.put(path, row)
        self.assertEqual(self.e.observe(self.witness), "match")
        for key, bad in (("finished_at", row["started_at"]), ("exit_code", False),
                         ("health", 1), ("activation_at", "invalid")):
            self.put(path, dict(row, **{key: bad}))
            self.assertEqual(self.e.observe(self.witness), "unknown")

    def test_sigkill_at_snapshot_exit(self):
        self.capture()
        self.finish()
        original = self.module.Evidence.snapshot

        @contextmanager
        def interrupt(evidence):
            with original(evidence) as values:
                yield values
                os.kill(os.getpid(), signal.SIGKILL)

        pid = os.fork()
        if not pid:
            try:
                with patch.object(self.module.Evidence, "snapshot", interrupt):
                    self.e.finalize()
            finally:
                os._exit(2)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), -signal.SIGKILL)
        self.assertTrue((self.store / (RID + ".commit")).exists())
        self.assertEqual(self.e.observe(), "unknown")
        with self.assertRaises(ValueError):
            self.e.finalize()
