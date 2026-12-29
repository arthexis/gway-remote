import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "abb_history", ROOT / "scripts/abb-reports-history.py"
)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class PrivateSnapshot(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, GITHUB_SHA="f" * 40)
        environment.start()
        self.addCleanup(environment.stop)
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        capacity = patch.object(app.shutil, "disk_usage")
        self.usage = capacity.start().return_value
        self.usage.free = 10**10
        self.addCleanup(capacity.stop)
        self.db = self.root / "warehouse.sqlite"
        self.side = self.root / "warehouse.sqlite.lineage.json"
        self.side.write_text("[]")
        self.dest = self.root / "12-1"
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.execute("pragma journal_mode=wal")
        with conn as c:
            c.executescript(
                "create table collector_latest(i);create table collector_cursors(i);insert into collector_latest values(1);"
            )

    def test_delete_refused_before_copy(self):
        other = self.root / "other.sqlite"
        with sqlite3.connect(other) as writer:
            writer.execute("create table t(i)")
            with self.assertRaises(ValueError):
                app.copy_snapshot(other, self.root, self.dest)
            self.assertFalse(self.dest.exists())
            self.assertEqual(
                writer.execute("pragma journal_mode").fetchone()[0], "delete"
            )
            writer.execute("insert into t values(1)")

    def test_pinned_wal_and_restore(self):
        with sqlite3.connect(self.db, timeout=0) as writer:
            writer.execute("create table extra(value)")
            writer.execute("insert into extra values(zeroblob(4194304))")
            writer.commit()
            original = app.pin

            def pin_then_commit(src):
                result = original(src)
                writer.execute("insert into collector_latest values(2)")
                writer.commit()
                return result

            with patch.object(app, "pin", side_effect=pin_then_commit):
                proof = app.backup(self.db, self.dest)
            self.assertGreater(proof["snapshot"]["pages"], 256)
            self.assertEqual(
                writer.execute("select count(*) from collector_latest").fetchone()[0], 2
            )
            for file in ("warehouse.sqlite", "restore.sqlite"):
                with sqlite3.connect(self.dest / file) as check:
                    self.assertEqual(
                        check.execute("select i from collector_latest").fetchall(),
                        [(1,)],
                    )

    def test_limits_release_reader(self):
        for name in ("MAX_WAL", "MAX_SECONDS"):
            with patch.object(app, name, -1), self.assertRaises(ValueError):
                app.copy_snapshot(self.db, self.root, self.dest)
            with sqlite3.connect(self.db, timeout=0) as writer:
                self.assertEqual(
                    writer.execute("pragma wal_checkpoint(truncate)").fetchone()[0], 0
                )
        self.assertFalse(self.dest.exists())

    def test_copy_restore_and_scope(self):
        before = app.checksum(self.db)
        proof = app.backup(self.db, self.dest)
        self.assertEqual(proof, app.verified(self.root, "12-1", self.db, True))
        self.assertEqual(app.checksum(self.dest / "restore.sqlite"), proof["sha256"])
        self.assertEqual(before, app.checksum(self.db))
        with self.assertRaises(FileExistsError):
            app.backup(self.db, self.dest)
        self.side.write_text("[{}]")
        with self.assertRaises(ValueError):
            app.verified(self.root, "12-1", self.db, True)
        with self.assertRaises(ValueError):
            app.verified(self.root, "../12-1", self.db, False)
        (self.dest / "warehouse.sqlite").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            app.verified(self.root, "12-1", self.db, False)

    def test_interruption_never_marks_verified(self):
        with patch.object(app, "check_copy", side_effect=ValueError):
            with self.assertRaises(ValueError):
                app.backup(self.db, self.dest)
        self.assertFalse((self.dest / "verified.json").exists())

    def test_low_space(self):
        self.usage.free = 0
        with self.assertRaises(ValueError):
            app.backup(self.db, self.dest)
        self.assertFalse(self.dest.exists())

    def test_controls(self):
        y = (ROOT / ".github/workflows/abb-reports-history.yml").read_text()
        for s in [
            "github.actor == 'arthexis'",
            "github.ref == 'refs/heads/main'",
            "ocpp-abb-1-deployment",
            "Linux, X64, ocpp-abb-1",
            "flock -n",
            "ocpp-reports-abb-admission.sh deploy",
            "timeout 35m",
        ]:
            self.assertIn(s, y)
        for s in [
            "sudo ",
            "systemctl restart",
            "upload-artifact",
            "gway-001",
            "pull_request",
        ]:
            self.assertNotIn(s, y)

    def test_plan_binding_and_one_call(self):
        import json
        from types import SimpleNamespace

        stage = self.root / "stage"
        stage.mkdir()
        import hashlib

        rev, sha, preview = "a" * 40, hashlib.sha256(b"fixture").hexdigest(), "c" * 64
        (stage / (sha + ".sanitized.json")).write_bytes(b"fixture")
        counts = dict(matched=1, new=1, held=1)
        (stage / "request.json").write_text(
            json.dumps(dict(sha256=sha, counts=counts, new_energy_wh=1))
        )
        (stage / (sha + ".json")).write_text(
            json.dumps(
                dict(
                    format="interface-json-sanitized",
                    attested=True,
                    source_id="a",
                    charge_point_id="b",
                )
            )
        )
        answer = dict(
            preview=preview,
            valid=True,
            counts=counts,
            new_energy_wh=1,
            records=[dict(disposition="held", zero_energy=True)],
        )
        with (
            patch.object(app, "ROOT", self.root),
            patch.object(app, "DB", self.db),
            patch.object(app, "verified", return_value={}),
            patch.object(
                Path,
                "resolve",
                return_value=Path("/opt/ocpp-reports/releases") / (rev + "-pkg"),
            ),
            patch.object(
                app.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(answer)),
            ) as command,
        ):
            with self.assertRaises(ValueError):
                app.history("import", rev, "1-1", "d" * 64, "2-1")
            self.assertEqual(command.call_count, 1)
            app.history("import", rev, "1-1", preview, "3-1")
            app.history("rollback", rev, "1-1", preview, "4-1")
            actions = [
                args.args[0][args.args[0].index("--action") + 1]
                for args in command.call_args_list
            ]
            self.assertEqual(actions, ["preview", "preview", "import", "rollback"])


class HostedAdmission(unittest.TestCase):
    def test_exact_attempt(self):
        module = importlib.util.spec_from_file_location(
            "admit", ROOT / "scripts/abb-reports-backup-admission.py"
        )
        admission = importlib.util.module_from_spec(module)
        module.loader.exec_module(admission)
        repo = dict(full_name="arthexis/gway-remote")
        owner = dict(login="arthexis")
        result = dict(
            id=123,
            run_attempt=2,
            workflow_id=55,
            path=".github/workflows/abb-reports-history.yml",
            head_sha="f" * 40,
            head_branch="main",
            event="workflow_dispatch",
            status="completed",
            conclusion="success",
            display_title="ABB Reports history backup",
            actor=owner,
            triggering_actor=owner,
            repository=repo,
            head_repository=repo,
        )
        job = dict(
            name="maintenance",
            status="completed",
            conclusion="success",
            labels=["ocpp-abb-1"],
        )

        def check(attempt, execution):
            responses = {
                "workflows/abb-reports-history.yml": {"id": 55},
                "runs/123/attempts/2": attempt,
                "runs/123/attempts/2/jobs": dict(jobs=[execution]),
            }
            with patch.object(admission, "api", side_effect=responses.__getitem__):
                admission.admit("123-2", "f" * 40)

        check(result, job)
        for key in result:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check({**result, key: dict(login="other", full_name="other")}, job)
        for field in ("conclusion", "labels", "name", "status"):
            with self.assertRaises(ValueError):
                check(result, {**job, field: "skipped"})
        with self.assertRaises(ValueError):
            admission.admit("../123-2", "f" * 40)

    def test_private_files_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "token.sha256"
            p.write_bytes(b"fixture")
            p.chmod(0o644)
            with self.assertRaises(ValueError):
                app.private(p)
            p.chmod(0o600)
            link = Path(d) / "link"
            link.symlink_to(p)
            with self.assertRaises(ValueError):
                app.private(link)
