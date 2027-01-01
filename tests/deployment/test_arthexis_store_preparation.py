"""Exercise the manual recipe's local activation boundary entirely in a fixture."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("activation", ROOT / "deploy/abb/arthexis-activate.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
run_preparation = app.run_preparation
REV = "a" * 40


def store(path, generation):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE base_schemageneration (generation INTEGER)")
        db.execute("INSERT INTO base_schemageneration VALUES (?)", (generation,))
        db.commit()


def prepare(target, image, custody, digest):
    path = custody / "pre-4.0"
    verified = path / "verified"
    verified.mkdir(parents=True)
    store(verified / "candidate.sqlite", 4)
    (verified / "archive.sqlite").write_bytes(image.read_bytes())
    (verified / "manifest.json").write_text(json.dumps(
        dict(snapshot_sha256=digest, integrity="ok", foreign_key_errors=0)))
    (verified / "private-report.json").write_text("{}")
    (path / "prepared.json").write_text(json.dumps(dict(
        before=digest, verified={p.name: app.fingerprint(p) for p in verified.iterdir()})))


class Preparation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.old = root / "releases" / ("b" * 40) / "source"
        self.new = root / "releases" / REV / "source"
        for path in (self.old, self.new, root / "backups"):
            path.mkdir(parents=True)
        (self.new.parent / ".complete").write_text(REV)
        (self.new / "VERSION").write_text("4.0.0")
        (root / "current").symlink_to(self.old)
        self.db = root / "db.sqlite3"
        store(self.db, 2)
        self.before = self.db.read_bytes()
        self.enterContext(patch.multiple(app, ROOT=root, DATA=root, DB=self.db, BACKUPS=root / "backups"))
        self.enterContext(patch.object(app.shutil, "chown"))
        self.enterContext(patch.object(app, "run"))
        self.enterContext(patch.object(app.subprocess, "check_output", return_value=""))
        self.ready = self.enterContext(patch.object(app, "ready"))
        self.migrate = self.enterContext(patch.object(app, "migrate"))
        self.runner = self.enterContext(patch.object(app, "run_preparation", side_effect=prepare))

    def test_legacy_then_current(self):
        app.activate(REV)
        self.assertEqual(app.generation(self.db), 4)
        self.assertEqual((app.ROOT / "current").resolve(), self.new)
        self.migrate.assert_not_called()
        self.assertIsNone(app.prepare_presentation(self.new, self.db))
        self.assertIsNone(app.prepare_presentation(self.new, None))
        self.runner.assert_called_once()

    def test_failure_preserves_old_selection_and_blocks_replay(self):
        self.runner.side_effect = RuntimeError("interrupted")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            app.activate(REV)
        self.assertEqual(self.db.read_bytes(), self.before)
        self.assertEqual((app.ROOT / "current").resolve(), self.old)
        with self.assertRaises(FileExistsError):
            app.activate(REV)
        self.runner.assert_called_once()
        self.migrate.assert_not_called()

    def test_invalid_result_cannot_activate(self):
        def tamper(target, image, custody, digest):
            prepare(target, image, custody, digest)
            (custody / "pre-4.0/verified/manifest.json").write_text("{}")
        self.runner.side_effect = tamper
        with self.assertRaisesRegex(RuntimeError, "evidence mismatch"):
            app.activate(REV)
        self.assertEqual(self.db.read_bytes(), self.before)
        self.assertEqual((app.ROOT / "current").resolve(), self.old)

    def test_no_rollback_over_possible_writes(self):
        self.ready.side_effect = RuntimeError("timeout")
        with self.assertRaisesRegex(RuntimeError, "possible new writes"):
            app.activate(REV)
        self.assertEqual(app.generation(self.db), 4)
        self.assertTrue((app.ROOT / ".activation-pending").exists())

    def test_live_instance_refused(self):
        with patch.object(app.subprocess, "check_output", return_value="arthexis-drive@1.service"):
            with self.assertRaisesRegex(RuntimeError, "not quiescent"):
                app.activate(REV)
        self.runner.assert_not_called()
        self.assertEqual(self.db.read_bytes(), self.before)

    def test_active_socket_leaves_web_and_mail_running(self):
        with patch.object(app.subprocess, "check_output", return_value="arthexis-drive.socket") as check:
            with self.assertRaisesRegex(RuntimeError, "not quiescent"):
                app.activate(REV)
        self.assertNotIn(app.SERVICE, check.call_args.args[0])
        app.run.assert_not_called()
        self.assertFalse((app.ROOT / ".activation-pending").exists())

    def test_changed_source_never_overwritten(self):
        def drift(*args):
            prepare(*args)
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("CREATE TABLE newer_content (id INTEGER)")
        self.runner.side_effect = drift
        with self.assertRaisesRegex(RuntimeError, "drift"):
            app.activate(REV)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM newer_content").fetchall(), [])
        self.assertEqual(app.generation(self.db), 2)

    def test_maintenance_receives_no_runtime_configuration(self):
        with patch.object(app.subprocess, "run") as child:
            child.return_value.stdout = b"prepared\n"
            child.return_value.returncode = 0
            run_preparation(self.new, self.db, app.BACKUPS, "f"*64)
            argv = child.call_args.args[0]
            self.assertIn("PrivateNetwork=yes", argv)
            self.assertIn("User=arthexis", argv)
            self.assertNotIn("EnvironmentFile=", " ".join(argv))
            self.assertEqual(argv[-4:], ["prepare-store", "/run/before.sqlite", "f"*64, "/run/custody"])
