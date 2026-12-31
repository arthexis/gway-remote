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

    def test_build_evidence(self):
        version = "3.45.1-1ubuntu2.15"
        sha = "d6f693bbe436937f429ed0456790d772fdb7e0c39b046761a26f032201fbd0b4"
        self.assertEqual(app.approved(version, sha)["version"], version)
        for build, actual in ((version, "0" * 64), (version + "0", sha),
                              ("3.45.1-1ubuntu2.13", sha)):
            with self.assertRaises(ValueError):
                app.approved(build, actual)
        with patch.dict(app.BUILDS, clear=True), self.assertRaises(ValueError):
            app.approved(version, sha)

    def test_inspect_refuses_unattested_15_before_warehouse_access(self):
        from types import SimpleNamespace

        info = SimpleNamespace(st_mode=0o100644, st_uid=0)
        with (
            patch.dict(os.environ, OP="inspect"),
            patch.object(app, "STATE", self.path.parent / "private"),
            patch.object(app, "DB", self.path),
            patch.object(app, "LIBRARY", self.path.parent / "libsqlite3.so"),
            patch.object(app.sqlite3, "sqlite_version_info", (3, 45, 1)),
            patch.object(Path, "read_text", return_value="VERSION_CODENAME=noble"),
            patch.object(app, "command", side_effect=[
                "3.45.1-1ubuntu2.15", f"{app.PACKAGE}: {app.LIBRARY}"]),
            patch.object(app, "digest", return_value=app.BUILDS["3.45.1-1ubuntu2.15"]["elf"]),
            patch.dict(app.BUILDS, clear=True),
            patch.object(Path, "lstat", return_value=info),
            patch.object(Path, "stat", return_value=info),
            patch.object(app, "services") as services,
            patch.object(app, "observe") as observe,
            patch.object(app, "transition") as change,
        ):
            with self.assertRaisesRegex(ValueError, "WAL-reset"):
                app.main()
            services.assert_not_called()
            observe.assert_not_called()
            change.assert_not_called()
        self.assertEqual(app.observe(self.path)[0], "delete")

    def test_loaded_elf_identity_not_just_filename(self):
        proc = self.path.parent / "proc"
        task = proc / "42"
        task.mkdir(parents=True)
        extension = Path(app._sqlite3.__file__).resolve()
        library = self.path.stat()

        def line(path, info):
            dev = f"{os.major(info.st_dev):x}:{os.minor(info.st_dev):x}"
            return f"10-20 r-xp 0 {dev} {info.st_ino} {path}\n"

        lib = line(app.LIBRARY, library)
        module = line(extension, extension.stat())
        maps = task / "maps"
        with patch.object(app, "PROC", proc):
            maps.write_text(lib + module)
            app.mapped(42, library, extension.stat())
            for text in (lib, module, lib.rstrip() + " (deleted)\n" + module,
                         line(app.LIBRARY, self.side.stat()) + module,
                         lib + module + line("/opt/libsqlite3.so", library)):
                maps.write_text(text)
                with self.assertRaises(ValueError):
                    app.mapped(42, library, extension.stat())
            maps.unlink()
            with self.assertRaises(OSError):
                app.mapped(42, library, extension.stat())

    def test_every_client_and_worker_must_match(self):
        names = sorted(app.CLIENTS | {app.CSMS})

        def systemctl(*args):
            if args[1] == "list-units":
                return "\n".join(names)
            name = args[2]
            return (f"MainPID={names.index(name)+10}\nActiveState=active\n"
                    f"User=ocpp-reports\nGroup=ocpp\nControlGroup=/system.slice/{name}")

        def workers(group, pid):
            return {pid, pid + 100}

        with (
            patch.object(app, "command", side_effect=systemctl),
            patch.object(app, "members", side_effect=workers),
            patch.object(app, "client_identity", side_effect=lambda p, _: p) as check,
            patch.object(app, "check_holders") as holders,
        ):
            result = app.services(())
            self.assertEqual(set(result), set(names))
            self.assertEqual(check.call_count, 2 * len(app.CLIENTS))
            checked = holders.call_args.args[0]
            self.assertNotIn(result[app.CSMS], checked)
            bad = max(checked)

            def refuse_worker(pid, objects):
                app.require(pid != bad, "different worker library")
                return pid

            check.side_effect = refuse_worker
            with self.assertRaisesRegex(ValueError, "worker"):
                app.services(())

    def test_unknown_warehouse_holder_is_refused(self):
        proc = self.path.parent / "proc"
        fd = proc / "42" / "fd"
        fd.mkdir(parents=True)
        (fd / "9").symlink_to(self.path)
        with (
            patch.object(app, "PROC", proc),
            patch.object(app, "DB", self.path),
            patch.object(app, "command", return_value="rw"),
        ):
            app.check_holders({42})
            with self.assertRaisesRegex(ValueError, "unreviewed"):
                app.check_holders(set())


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
