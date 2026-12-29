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
