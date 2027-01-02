"""Offline crash recovery on a real ledger and Linux package exchange."""
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests.support.ledger_migration_1359 import legacy_fixture

spec = importlib.util.spec_from_file_location(
    "console", Path(__file__).resolve().parents[2] / "scripts/enrollment_console.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
c.load_release()


class ConsoleTests(unittest.TestCase):
    def override(self, obj, name, value):
        swap = patch.object(obj, name, value)
        swap.start()
        self.addCleanup(swap.stop)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.owner = os.getuid()
        self.events = []
        self.active = False
        self.fence = root / "fence"
        db = root / "ledger"
        self.folder = root / "receipt"
        self.folder.mkdir(mode=0o700)
        source, live = root / "source", root / "gway_remote"
        source.mkdir()
        for name in ("a", "b", "c", "d"):
            (source / (name + ".py")).write_bytes(b"old")
        shutil.copytree(source, live)
        self.override(c.pkg, "BASELINE", c.pkg.digest(c.pkg.inventory(source)))
        self.override(c.q, "APPROVED", {})
        (source / "a.py").write_bytes(b"reviewed")
        cache = live / "__pycache__"
        cache.mkdir()
        for name in ("a", "b", "c", "d"):
            f = cache / (name + ".cpython-310.pyc")
            f.write_bytes(b"old")
            f.chmod(0o664)
        for name in ("simulator_runner", "simulator_network", "simulator_exit_monitor"):
            f = live / (name + ".py")
            f.write_bytes(b"rejected")
            f.chmod(0o664)
        with closing(sqlite3.connect(db)) as conn:
            legacy_fixture(conn, policy=True)
            conn.execute("ALTER TABLE bootstrap_sessions DROP COLUMN windows_public_key")
            conn.commit()
        for name, value in (("FENCE", self.fence), ("LEDGER", db), ("BACKUPS", root),
                            ("INSTALLED", live), ("SOURCE", source)):
            self.override(c.m, name, value)
        self.override(c.m, "verify_launcher", lambda: None)
        self.override(c.m, "protected_storage", lambda: None)
        self.override(c, "protected", lambda p, *a, **kw: p.lstat())
        self.override(c, "wiring", lambda: None)
        self.override(c, "idle", lambda _: None)
        for name in ("arm_fence", "verify_fence", "release_fence"):
            fn = getattr(c.m, name)
            self.override(c.m, name, lambda *args, fn=fn: fn(self.fence, self.owner))
        self.override(c, "run", lambda *args: "")
        self.override(c, "ctl", self.control)
        self.override(c, "prop", self.prop)
        self.override(c, "healthy", lambda: self.assertTrue(self.active))
        self.override(c, "refresh", lambda incident: self.events.append("refresh"))
        scan = c.q._scan
        self.override(c.q, "_scan", lambda path, expected, owner, *args:
                      scan(path, expected, self.owner, *args))
        for obj, name in ((c.q, "ticket"), (c.q, "exchange"), (c.m, "verify_installed")):
            fn = getattr(obj, name)
            self.override(obj, name, lambda *args, fn=fn: fn(*args, owner=self.owner))
        self.token = c.q.ticket(source, live)
        self.sha = "a" * 40
        c.record(self.sha, "100", self.token, "admitted")
        self.folder = c.bind(self.sha, "100")

    def control(self, action):
        self.events.append(action)
        if action == "start":
            self.assertFalse(self.fence.exists())
            self.assertEqual(c.schema(), "current")
            c.installed()
            self.active = True
        elif action == "stop":
            self.active = False

    def prop(self, name):
        return {"DropInPaths": str(self.fence), "ActiveState": "active" if self.active else "inactive",
                "MainPID": "345" if self.active else "0"}[name]

    def resume(self):
        c.forward(self.folder, self.token, (self.folder / "starting").exists(), lambda: None)

    def test_pre_exchange_active_fenced_and_double_confirmation(self):
        self.active = True
        self.resume()
        self.assertEqual(self.events, ["stop", "refresh", "reset-failed", "start"])
        self.assertTrue((self.folder / "complete").exists())
        self.assertEqual(len(list(c.m.BACKUPS.glob("enrollment-pre-*.sqlite3"))), 1)

    def test_transaction_failure_after_exchange_and_resume(self):
        with patch.object(c.m.profiles, "apply_in_transaction", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.resume()
        self.assertEqual(c.schema(), "legacy-pre-windows")
        self.assertTrue(self.fence.exists())
        c.installed()
        self.resume()
        self.assertTrue(self.active)

    def test_crash_after_sql_preserves_current_and_refuses_bad_quarantine(self):
        with patch.object(c, "refresh", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.resume()
        self.assertEqual(c.schema(), "current")
        self.assertTrue(self.fence.exists())
        archive = next(c.m.BACKUPS.glob(".enrollment-quarantine-*"))
        next(archive.glob("*.bin")).write_bytes(b"tamper")
        with self.assertRaises(RuntimeError):
            self.resume()
        self.assertFalse(self.active)

    def test_failed_start_rearms_and_retry_never_replays_sql(self):
        with patch.object(c, "healthy", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.resume()
        self.assertTrue(self.fence.exists())
        self.assertFalse(self.active)
        c.m.release_fence()  # model power loss in the release/start gap
        with patch.object(c.m, "migrate_release", side_effect=AssertionError):
            self.resume()
        self.assertTrue(self.active)

    def test_no_unfenced_first_attempt_or_wrong_ticket(self):
        c.m.release_fence()
        with self.assertRaises(RuntimeError):
            self.resume()
        self.assertFalse(self.events)
        c.arm_owned(self.folder)
        self.token = "0" * 64
        with self.assertRaises(RuntimeError):
            self.resume()
        self.assertFalse(self.active)

    def test_previous_run_cannot_claim_next_fence_even_after_release(self):
        # Same reviewed SHA, ledger inode and ticket. Only RUN differs.
        c.record(self.sha, "100", self.token, "starting")
        c.record(self.sha, "101", self.token, "admitted")
        newer, _, _ = c.receipt(self.sha, "101")
        with self.assertRaises(RuntimeError):
            c.receipt(self.sha, "100")
        with self.assertRaises(RuntimeError):
            self.resume()
        self.assertFalse(self.events)
        c.check_owner(newer)
        c.record(self.sha, "101", self.token, "starting")
        with self.assertRaises(RuntimeError):
            c.receipt(self.sha, "100")
        with self.assertRaises(RuntimeError):
            c.arm_owned(self.folder)
        self.assertFalse(self.fence.exists())
        c.arm_owned(newer)
        c.check_owner(newer)

    def test_identical_unbound_dropin_rejected_before_stop(self):
        c.m.release_fence()
        c.m.arm_fence()
        with self.assertRaises(RuntimeError):
            self.resume()
        self.assertFalse(self.events)

    def test_killed_writer_hot_journal_is_preserved_before_engine_recovery(self):
        path = c.m.LEDGER
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE operations SET detail=zeroblob(1048576) WHERE id='2'")
            db.commit()
        result = subprocess.run([sys.executable, "-I", "-B", "-c", """
import os,signal,sqlite3,sys
db=sqlite3.connect(sys.argv[1])
assert db.execute("PRAGMA journal_mode=DELETE").fetchone()[0]=='delete'
db.execute("PRAGMA synchronous=FULL")
db.execute("PRAGMA cache_size=3")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE operations SET detail=randomblob(1048576) WHERE id='2'")
os.kill(os.getpid(), signal.SIGKILL)
""", str(path)], timeout=20)
        self.assertEqual(result.returncode, -signal.SIGKILL)
        journal = Path(str(path) + "-journal")
        raw = {f.name: f.read_bytes() for f in (path, journal)}
        with self.assertRaises(sqlite3.OperationalError):
            c.schema()
        self.resume()
        evidence, = self.folder.glob("incident-*")
        for name, data in raw.items():
            self.assertEqual((evidence / name).read_bytes(), data)
        self.assertEqual(c.schema(), "current")
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT detail=zeroblob(1048576) FROM operations WHERE id='2'").fetchone(), (1,))
        self.assertTrue(self.active)

    def test_unverified_incident_stops_before_sqlite_write(self):
        journal = Path(str(c.m.LEDGER) + "-journal")
        journal.write_bytes(b"synthetic")
        incident = c.capture(self.folder)
        (incident / journal.name).write_bytes(b"tampered")
        with patch.object(c.sqlite3, "connect", side_effect=AssertionError), self.assertRaises(RuntimeError):
            c.recover_journal(incident, self.folder, lambda: None)
        self.assertTrue(self.fence.exists())

    def test_invalid_ledger_stays_fenced_without_replay(self):
        c.m.LEDGER.write_bytes(b"broken" * 256)
        Path(str(c.m.LEDGER) + "-journal").write_bytes(b"unusable")
        with patch.object(c.m, "migrate_release", side_effect=AssertionError), self.assertRaises(sqlite3.DatabaseError):
            self.resume()
        self.assertTrue(self.fence.exists())
        self.assertFalse(self.active)
        evidence, = self.folder.glob("incident-*")
        self.assertEqual((evidence / "ledger-journal").read_bytes(), b"unusable")

    def test_wal_capture_includes_receipt_without_checkpoint(self):
        with closing(sqlite3.connect(c.m.LEDGER)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("UPDATE operations SET detail='after-cut' WHERE id='2'")
            db.commit()
            folder = c.capture(self.folder)
            self.assertTrue((folder / "ledger-wal").exists())
            self.assertTrue((folder / "ledger-shm").exists())
            shutil.copytree(folder, self.folder / "work")
        with closing(sqlite3.connect(self.folder / "work/ledger")) as copied:
            self.assertEqual(copied.execute("SELECT detail FROM operations WHERE id='2'").fetchone()[0], "after-cut")

    def test_receipt_binds_revision_run_and_inode(self):
        sha = "a" * 40
        c.m.release_fence()
        c.record(sha, "123", self.token, "admitted")
        self.assertEqual(c.receipt(sha, "123")[1], self.token)
        with self.assertRaises(RuntimeError):
            c.receipt("b" * 40, "123")
        with self.assertRaises(OSError):
            c.receipt(sha, "124")
        c.m.LEDGER.rename(self.folder / "original")
        c.m.LEDGER.touch()
        with self.assertRaises(RuntimeError):
            c.receipt(sha, "123")


class ConsoleGuardTests(unittest.TestCase):
    def test_readiness_requires_exact_loopback_and_stable_owner(self):
        def prop(name):
            return "321" if name == "MainPID" else "active"

        line = 'LISTEN 0 128 127.0.0.1:8788 0.0.0.0:* users:(("python",pid=321,fd=3))'
        with patch.object(c, "prop", prop), patch.object(c.time, "sleep"), patch.object(c, "run") as run:
            run.return_value = line
            c.healthy()
            self.assertEqual(run.call_count, 2)
            for reply in ("", line.replace("321", "654"), line.replace("127.0.0.1", "0.0.0.0"),
                          line + "\n" + line):
                run.return_value = reply
                with self.assertRaises(RuntimeError):
                    c.healthy()

    def test_operator_lock_excludes_concurrent_recovery(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home).resolve() / ".local/state/gway-remote/deploy.lock"
            path.parent.mkdir(mode=0o700, parents=True)
            path.touch(mode=0o600)
            from types import SimpleNamespace
            user = SimpleNamespace(pw_dir=str(Path(home).resolve()), pw_uid=os.getuid())
            with patch.object(c.pwd, "getpwnam", return_value=user):
                fd, held = c.lock()
                try:
                    self.assertEqual(held, path)
                    with self.assertRaises(BlockingIOError):
                        c.lock()
                finally:
                    os.close(fd)

    def test_open_ledger_blocks_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            path.touch()
            with path.open("rb") as stream, patch.object(Path, "glob", return_value=[Path("/proc/self/fd")]):
                with self.assertRaises(RuntimeError):
                    c.idle({path: c.q.identity(os.fstat(stream.fileno()))})
