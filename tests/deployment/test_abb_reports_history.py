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
        environment = patch.dict(
            os.environ, GITHUB_SHA="f" * 40, BACKUP_ORIGIN="f" * 40
        )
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
        with sqlite3.connect(self.db) as c:
            c.executescript(
                "create table collector_latest(i);create table collector_cursors(i);insert into collector_latest values(1);"
            )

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

    def test_offline_attestation(self):
        import json

        proof = app.backup(self.db, self.dest)
        with patch.dict(os.environ, OFFLINE="true"):

            def env(action):
                return app.import_environment(
                    "test", action, proof, "12-1", "plan", "c" * 64
                )

            for action in ("rollback", "preview"):
                self.assertNotIn("REPORTS_RUNNER_BACKUP", env(action))
            with self.assertRaises(ValueError):
                env("import")
            proof = dict(proof, offline_delete=True)
            self.assertEqual(env("import")["REPORTS_RUNNER_SEAL"], "c" * 64)
            self.assertEqual(
                env("preflight")["REPORTS_RUNNER_PREFLIGHT"],
                env("import")["REPORTS_RUNNER_BACKUP"],
            )
            with (
                patch.dict(os.environ, BACKUP_ORIGIN="e" * 40),
                self.assertRaises(ValueError),
            ):
                env("import")
            self.assertEqual(
                json.loads(env("import")["REPORTS_RUNNER_BACKUP"]),
                dict(run="12-1", workflow="f" * 40, preview="plan", proof=proof),
            )
            with patch.dict(proof, verified=0), self.assertRaises(ValueError):
                env("import")
        (self.dest / "restore.sqlite.lineage.json").write_text("changed")
        with self.assertRaises(ValueError):
            app.verified(self.root, "12-1", self.db, True)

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
        import json, hashlib

        old = dict(result, head_sha=admission.PREVIOUS)
        compare = json.dumps(
            dict(status="ahead", merge_base_commit=dict(sha=admission.PREVIOUS))
        ).encode()
        with patch.dict(
            admission.MANIFEST,
            {name: hashlib.sha256(b"file").hexdigest() for name in admission.MANIFEST},
        ):
            with patch.object(
                admission.subprocess,
                "check_output",
                side_effect=[compare, b"file", b"file"],
            ):
                check(old, job)
            for bad in ([compare, b"wrong"], [b'{"status":"diverged"}']):
                with (
                    patch.object(admission.subprocess, "check_output", side_effect=bad),
                    self.assertRaises(ValueError),
                ):
                    check(old, job)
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


class OfflineWindow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "warehouse.sqlite"
        with sqlite3.connect(self.path) as c:
            c.executescript(
                "create table collector_cursors(source_id,sequence); insert into collector_cursors values('a',1);create table collector_latest(i);"
            )
        self.calls = []
        self.down = False

        def cmd(*args, **kw):
            self.calls.append(args)
            if "is-active" in args:
                return "active"
            if args[:4] == ("sudo", "-n", app.CTL, "stop") and args[4:] == app.UNITS:
                self.down = True
            if args[:4] == ("sudo", "-n", app.CTL, "start"):
                self.down = False
                self.assertEqual(args[4:], app.UNITS)
            return ""

        def props(unit, fields):
            if fields.startswith("ExecStart"):
                return {"ExecStart": str(self.path)}
            return dict(
                ActiveState="inactive" if self.down and unit != app.CSMS else "active",
                MainPID="123",
            )

        for guard in (
            patch.object(app, "DB", self.path),
            patch.object(app, "command", cmd),
            patch.object(app, "properties", props),
            patch.object(app.shutil, "disk_usage"),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        app.shutil.disk_usage.return_value.free = 20 * 1024**3

    def test_prearmed_rescue_and_restart_on_error(self):
        with self.assertRaises(TimeoutError):
            with app.offline(self.path, "123-1", 120):
                self.assertTrue(self.down)
                raise TimeoutError
        self.assertFalse(self.down)
        self.assertIn("/usr/bin/systemd-run", self.calls[2])
        self.assertEqual(self.calls[4][4:], app.UNITS)
        self.assertFalse(any(app.CSMS in cmd for cmd in self.calls))

    def test_no_stop_without_rescue(self):
        with (
            patch.object(app, "command", side_effect=[None, None, RuntimeError]),
            self.assertRaises(RuntimeError),
        ):
            with app.offline(self.path, "123-1", 120):
                self.fail()
        self.assertFalse(self.down)

    def test_cursor_change_refused_then_catchup(self):
        with self.assertRaises(ValueError):
            with app.offline(self.path, "123-1", 120):
                with sqlite3.connect(self.path) as c:
                    c.execute("update collector_cursors set sequence=2")
        self.assertFalse(self.down)
        app.monotone({"a": 1}, app.cursors(self.path))
        with self.assertRaises(ValueError):
            app.monotone({"a": 3}, app.cursors(self.path))

    def test_offline_copy_and_restore(self):
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        Path(str(self.path) + ".lineage.json").write_text("[]")
        dest = self.path.parent / "123-1"
        with patch.dict(os.environ, GITHUB_SHA="a" * 40, BACKUP_ORIGIN="a" * 40):
            receipt = app.backup(self.path, dest, "123-1")
            self.assertTrue(receipt["offline_delete"])
            self.assertFalse(self.down)
            self.assertEqual(app.cursors(dest / "restore.sqlite"), {"a": 1})
            self.assertEqual(
                app.verified(self.path.parent, "123-1", self.path, True), receipt
            )
