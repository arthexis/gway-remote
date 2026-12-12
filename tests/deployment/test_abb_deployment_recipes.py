"""Offline acceptance for the ABB stage and Arthexis recovery boundaries."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


stage = module("abb_stage", "scripts/stage-abb-deployments.py")
activation = module("abb_activation", "deploy/abb/arthexis-activate.py")
SHA = "a" * 40


class AbbRecipesTests(unittest.TestCase):
    def test_exact_pin_render_and_shell_syntax(self):
        template = (ROOT / "deploy/abb/deploy.sh.in").read_bytes()
        for app, repo in stage.APPS.items():
            result = stage.rendered(template, app, SHA)
            self.assertIn(("application=" + repo).encode(), result)
            self.assertIn(("revision=" + SHA).encode(), result)
            self.assertNotIn(b"@REVISION@", result)
            subprocess.run(["bash", "-n"], input=result, check=True)
        with self.assertRaises(ValueError):
            stage.rendered(template, "ocpp_csms", SHA)
        with self.assertRaises(ValueError):
            stage.rendered(template, "arthexis", "main")

    def test_stage_does_not_execute_product_installers(self):
        pins = {"arthexis": SHA, "ocpp_reports": SHA}
        def fake(*args):
            if args[0] == "git":
                return SHA + "\trefs/heads/main"
            if args[0] == "ansible-inventory":
                return json.dumps({"remote_managed_repositories": [],
                                   "abb_deployment_repositories": ["arthexis", "ocpp-reports"]})
            if args[0] == "cat":
                return "watchtower"
            self.assertEqual(args[:3], ("systemctl", "is-active", "--quiet"))
            return ""
        with patch.object(stage, "run", side_effect=fake), \
                patch.object(stage, "read_root_file", return_value=b"fixture"), \
                patch.object(stage, "atomic") as write, patch.object(stage, "mkdir") as mkdir:
            result = stage.stage(pins, apply=False)
            self.assertEqual(result, {"status": "planned", "applications": pins})
            write.assert_not_called()
            mkdir.assert_not_called()

    def test_stage_fails_before_mutation_on_main_drift(self):
        with patch.object(stage, "run", return_value="b" * 40 + "\trefs/heads/main"), \
                patch.object(stage, "atomic") as write, patch.object(stage, "mkdir") as mkdir:
            with self.assertRaisesRegex(RuntimeError, "main has changed"):
                stage.stage({"arthexis": SHA, "ocpp_reports": SHA}, apply=True)
            write.assert_not_called()
            mkdir.assert_not_called()

    def test_disposable_sqlite_backup_preserves_exact_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = path / "source.sqlite"
            copy = path / "backup.sqlite"
            with sqlite3.connect(source) as db:
                db.execute("CREATE TABLE retained (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO retained VALUES (1, 'before')")
            activation.backup(source, copy)
            with sqlite3.connect(source) as db:
                db.execute("UPDATE retained SET value='after'")
            with sqlite3.connect(copy) as db:
                self.assertEqual(db.execute("SELECT * FROM retained").fetchall(), [(1, "before")])
            self.assertEqual(copy.stat().st_mode & 0o777, 0o600)

    def test_migrations_run_under_private_slice_and_identity(self):
        with patch.object(activation, "run") as run:
            activation.migrate(Path("/fixture"), ["migrate", "--noinput"])
            argv = run.call_args.args
            self.assertIn("--slice=arthexis.slice", argv)
            self.assertIn("User=arthexis", argv)
            self.assertIn("EnvironmentFile=/etc/arthexis/runtime.env", argv)
            self.assertNotIn("sudo", argv)

    def test_failed_first_install_preserves_database_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "db.sqlite3"
            failed = root / "evidence"
            failed.mkdir()
            with sqlite3.connect(source) as db:
                db.execute("CREATE TABLE retained (id INTEGER)")
            with patch.object(activation, "DB", source), patch.object(activation, "DATA", root):
                activation.restore(None, failed)
            self.assertFalse(source.exists())
            activation.checked_db(failed / "db.sqlite3")
