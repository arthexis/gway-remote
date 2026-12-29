import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "journal", ROOT / "scripts/abb-reports-journal.py"
)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class Transition(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(
                "CREATE TABLE collector_cursors(source_id,sequence); INSERT INTO collector_cursors VALUES('a',1);"
            )
        self.path.chmod(0o660)
        self.side = Path(str(self.path) + ".lineage.json")
        self.side.write_text("[]")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("create table collector_latest(i)")

    def test_roundtrip_keeps_commits(self):
        app.transition(self.path, "enable-wal")
        self.assertEqual(app.observe(self.path), ("wal", {"a": 1}))
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("update collector_cursors set sequence=2")
            writer.commit()
            for ext in ("-wal", "-shm"):
                self.assertEqual(Path(str(self.path) + ext).stat().st_mode & 511, 0o660)
        app.transition(self.path, "revert-delete")
        self.assertEqual(app.observe(self.path), ("delete", {"a": 2}))

    def test_reader_blocks_transition(self):
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN")
            app.state(other)
            with self.assertRaises((sqlite3.OperationalError, ValueError)):
                app.transition(self.path, "enable-wal")
        self.assertEqual(app.observe(self.path)[0], "delete")

    def test_busy_checkpoint_refuses_reversal(self):
        app.transition(self.path, "enable-wal")
        with (
            closing(sqlite3.connect(self.path)) as reader,
            closing(sqlite3.connect(self.path)) as writer,
        ):
            reader.execute("BEGIN")
            app.state(reader)
            writer.execute("update collector_cursors set sequence=3")
            writer.commit()
            with self.assertRaises(ValueError):
                app.transition(self.path, "revert-delete")
        self.assertEqual(app.observe(self.path), ("wal", {"a": 3}))

    def test_inspection_claim(self):
        private = self.path.parent / "state"
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        with (
            patch.object(app, "DB", self.path),
            patch.object(app, "STATE", private),
            patch.object(app, "runtime", return_value=("ok", 0)),
            patch.object(app, "services", return_value={"a": 1}),
            patch.object(app, "storage", return_value=(0, 1)),
            patch.dict(
                os.environ,
                OP="inspect",
                REV="a" * 40,
                GITHUB_SHA="b" * 40,
                GITHUB_RUN_ID="1",
            ),
        ):
            app.main()
            key = next(private.iterdir()).name
            os.environ.update(OP="enable-wal", INSPECTION=key)
            with (
                patch.object(app.time, "time", return_value=0),
                self.assertRaises(ValueError),
            ):
                app.main()
            os.environ.update(OP="backup-delete")
            app.main()
            os.environ.update(OP="inspect")
            app.main()
            key = next(
                p.name for p in private.iterdir() if len(p.name) == 64 and p.name != key
            )
            os.environ.update(
                OP="enable-wal", DELETE_RUN="1", GITHUB_RUN_ID="2", INSPECTION=key
            )
            app.main()
            self.assertTrue((private / (key + ".claimed")).exists())
            with self.assertRaises(ValueError):
                app.main()

    def test_fixed_runner(self):
        y = (ROOT / ".github/workflows/abb-reports-journal.yml").read_text()
        for token in (
            "github.ref == 'refs/heads/main'",
            "github.actor == 'arthexis'",
            "ocpp-abb-1-deployment",
            "X64, ocpp-abb-1",
            "flock -n",
            "default: inspect",
        ):
            self.assertIn(token, y)
        for token in (
            "sudo ",
            "systemctl stop",
            "systemctl restart",
            "gway-001",
            "upload-artifact",
        ):
            self.assertNotIn(token, y)

    def test_capture_blocks_writer_only_until_copy(self):
        folder = self.path.parent / "backup"
        original = app.state
        calls = []

        def probe(db):
            if db.in_transaction:
                with closing(sqlite3.connect(self.path, timeout=0)) as conn:
                    with self.assertRaises(sqlite3.OperationalError):
                        conn.execute("begin immediate")
                    calls.append(1)
            return original(db)

        with patch.object(app, "state", probe):
            app.protect(self.path, folder, {})
        self.assertTrue(calls)
        with closing(sqlite3.connect(self.path, timeout=0)) as conn:
            conn.execute("update collector_cursors set sequence=2")
            conn.commit()
        app.check_backup(self.path, folder, {})
        self.assertEqual(app.observe(self.path), ("delete", {"a": 2}))
        self.assertEqual(app.observe(folder / "restore.sqlite"), ("delete", {"a": 1}))
        self.side.write_text("[{}]")
        with self.assertRaises(ValueError):
            app.check_backup(self.path, folder, {})
        self.side.write_text("[]")
        (folder / "restore.sqlite").write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            app.check_backup(self.path, folder, {})

    def test_capture_timeout_releases_lock(self):
        folder = self.path.parent / "aborted"
        with (
            patch.object(app, "CAPTURE_LIMIT", 0),
            patch.object(app, "preflight"),
            self.assertRaises(ValueError),
        ):
            app.protect(self.path, folder, {})
        self.assertFalse((folder / "verified.json").exists())
        with closing(sqlite3.connect(self.path, timeout=0)) as conn:
            conn.execute("begin immediate")
            conn.rollback()
        self.assertEqual(app.observe(self.path)[0], "delete")
