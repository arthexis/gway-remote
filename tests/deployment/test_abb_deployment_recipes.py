"""Offline acceptance for the ABB stage and Arthexis recovery boundaries."""
import importlib.util
import json
import os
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

    def test_arthexis_has_one_root_owned_source_acquisition(self):
        template = (ROOT / "deploy/abb/deploy.sh.in").read_text()
        prefix, branches = template.split('if [[ "$application" == ocpp-reports ]]; then', 1)
        reports, arthexis = branches.split("\nelse\n", 1)
        self.assertNotIn("git clone", prefix)
        self.assertIn("git clone", reports)
        self.assertNotIn("git clone", arthexis)
        self.assertIn("arthexis-acquire.sh", arthexis)
        acquisition = (ROOT / "deploy/abb/arthexis-acquire.sh").read_text()
        self.assertEqual(acquisition.count("git clone"), 1)
        self.assertIn('git -C "$source" rev-parse HEAD) == "$1"', acquisition)
        self.assertIn('git -C "$source" status --porcelain --untracked-files=all', acquisition)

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
            self.assertIn("EnvironmentFile=-/etc/arthexis/site.env", argv)
            self.assertIn("EnvironmentFile=-/etc/arthexis/mail.env", argv)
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

    def test_failed_upgrade_restores_prior_pointer_and_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "app"
            data = Path(directory) / "data"
            backups = Path(directory) / "backups"
            for path in (root, data, backups):
                path.mkdir()
            old = root / "releases" / ("b" * 40) / "source"
            target = root / "releases" / SHA / "source"
            old.mkdir(parents=True)
            target.mkdir(parents=True)
            (target.parent / ".complete").write_text(SHA + "\n")
            (root / "current").symlink_to(old)
            database = data / "db.sqlite3"
            with sqlite3.connect(database) as db:
                db.execute("CREATE TABLE retained (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO retained VALUES (1, 'before')")
            def failed_migration(*args):
                with sqlite3.connect(database) as db:
                    db.execute("UPDATE retained SET value='after'")
                raise RuntimeError("synthetic migration failure")
            with patch.multiple(activation, ROOT=root, DATA=data, BACKUPS=backups, DB=database), \
                    patch.object(activation, "run"), patch.object(activation, "ready"), \
                    patch.object(activation, "migrate", side_effect=failed_migration), \
                    patch.object(activation.shutil, "chown"):
                with self.assertRaisesRegex(RuntimeError, "synthetic migration failure"):
                    activation.activate(SHA)
            self.assertEqual((root / "current").resolve(), old)
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("SELECT value FROM retained").fetchone(), ("before",))
            evidence = next(backups.iterdir())
            self.assertTrue((evidence / "rolled-back.json").is_file())
            self.assertFalse((root / ".activation-pending").exists())
            with sqlite3.connect(evidence / "db.sqlite3") as db:
                self.assertEqual(db.execute("SELECT value FROM retained").fetchone(), ("after",))

    def test_policy_publication_occurs_after_both_recipe_files(self):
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
                patch.object(stage, "require_dir"), patch.object(stage, "mkdir"), \
                patch.object(stage.pwd, "getpwnam") as owner, patch.object(stage, "atomic") as write:
            owner.return_value.pw_uid = 1000
            owner.return_value.pw_gid = 1000
            self.assertEqual(stage.stage(pins, apply=True)["status"], "staged")
            paths = [call.args[0] for call in write.call_args_list]
            self.assertEqual(paths[-1], stage.POLICY)
            for repo in ("arthexis", "ocpp-reports"):
                self.assertIn(stage.ROOT / repo / SHA / "deploy.sh", paths[:-1])

    def test_health_cannot_accept_unrelated_loopback_listener(self):
        pid = os.getpid()
        def output(argv, **kwargs):
            if argv[0] == "systemctl":
                return str(pid) + "\n"
            return 'LISTEN 0 10 127.0.0.1:8888 0.0.0.0:* users:(("other",pid=999999999,fd=5))\n'
        with patch.object(activation.subprocess, "run"), \
                patch.object(activation.subprocess, "check_output", side_effect=output), \
                patch.object(activation.time, "sleep"), patch.object(activation, "urlopen") as http:
            with self.assertRaisesRegex(RuntimeError, "health not verified"):
                activation.ready(Path.cwd())
            http.assert_not_called()


class MailIsolationTests(unittest.TestCase):
    def test_timer_scheduled_without_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            cmd = target / "apps/base/management/commands/mail_drain.py"
            cmd.parent.mkdir(parents=True)
            cmd.touch()
            with patch.object(activation, "run") as run, patch.object(activation, "migrate") as migrate:
                activation.schedule_mail(target)
                migrate.assert_not_called()
                self.assertEqual([c.args for c in run.call_args_list], [
                    ("systemctl", "enable", "arthexis-mail.timer"),
                    ("systemctl", "start", "--no-block", "arthexis-mail.timer"),
                ])

    def test_worker_has_separate_hard_deadline_and_timer(self):
        recipe = (ROOT / "deploy/abb/arthexis.yml").read_text()
        self.assertIn("TimeoutStartSec=45", recipe)
        self.assertIn("OnUnitInactiveSec=60s", recipe)
        self.assertIn("ConditionPathExists=!/opt/arthexis/.activation-pending", recipe)
        self.assertIn("MemoryMax=256M", recipe)
        runtime = recipe.split("Install isolated loopback service", 1)[1].split("Install independent bounded mail worker", 1)[0]
        self.assertNotIn("arthexis-mail", runtime)
        self.assertNotIn("network-online.target", runtime)
