"""Synthetic preflight and hosted admission for explicit enrollment maintenance."""
from contextlib import closing
from pathlib import Path
import runpy
import os
import sys
import sqlite3
import subprocess
import tempfile
import shutil
from unittest.mock import patch
import unittest

from gway_remote import bootstrap_profile_migration, enrollment_id_migration
from gway_remote.enrollment_maintenance_preflight import (
    FENCE_CONTENT, arm_fence, disposition, migrate_release, ready, release_fence,
    verify_fence, verify_installed, schema_report,
)
from tests.support.ledger_migration_1359 import assert_migrated, legacy_fixture, projection

ROOT = Path(__file__).resolve().parents[2]
NOW = "2026-01-01T00:00:00+00:00"


class EnrollmentMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.sqlite"
        self.backups = Path(self.temp.name) / "backup"
        self.backups.mkdir()
        with closing(sqlite3.connect(self.path)) as db:
            legacy_fixture(db, policy=True)

    def preflight(self):
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                return ready(db, NOW)
            finally:
                self.assertEqual(self.path.read_bytes(), before)

    def test_rehearse_both_migrations_and_decline_partial(self):
        self.assertEqual(self.preflight(), "legacy")
        self.assertEqual(enrollment_id_migration.migrate(self.path, self.backups), "migrated")
        with self.assertRaisesRegex(RuntimeError, "partial migration"):
            self.preflight()
        self.assertEqual(bootstrap_profile_migration.migrate(self.path, self.backups), "migrated")
        self.assertEqual(self.preflight(), "current")
        self.assertEqual(len(list(self.backups.iterdir())), 2)

    def test_live_session_blocks_before_first_migration(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at) VALUES "
                       "('inv','gway-901','synthetic','2099-01-01T00:00:00+00:00')")
            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                       "VALUES ('session','synthetic','inv','gway-901','2099-01-01T00:00:00+00:00')")
            db.commit()
        with self.assertRaisesRegex(RuntimeError, "live bootstrap"):
            self.preflight()
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_pending_lifecycle_blocks_before_write(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE operations SET state='reserved' WHERE id='2'")
            db.commit()
        with self.assertRaisesRegex(RuntimeError, "pending enrollment"):
            self.preflight()
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_atomic_release_retains_data_and_idempotence(self):
        with closing(sqlite3.connect(self.path)) as db:
            before = projection(db)
        self.assertEqual(migrate_release(self.path, self.backups), "migrated")
        with closing(sqlite3.connect(self.path)) as db:
            ids = assert_migrated(self, db, before)
        self.assertEqual(migrate_release(self.path, self.backups), "already_current")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(assert_migrated(self, db, before), ids)
        backups = list(self.backups.iterdir())
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as saved:
            self.assertEqual(projection(saved), before)
            self.assertEqual(disposition(saved), "legacy")

    def test_second_migration_failure_rolls_back_first(self):
        with closing(sqlite3.connect(self.path)) as db:
            before = projection(db)
        def fail(db):
            self.assertEqual(enrollment_id_migration._schema_state(db), "current")
            # Simulate a failure after 002 wrote to the same transaction.
            original(db)
            raise RuntimeError("synthetic second migration failure")
        original = bootstrap_profile_migration.apply_in_transaction
        with patch.object(bootstrap_profile_migration, "apply_in_transaction", fail):
            with self.assertRaisesRegex(RuntimeError, "synthetic second"):
                migrate_release(self.path, self.backups)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(disposition(db), "legacy")
            self.assertEqual(projection(db), before)

    def test_concurrent_writer_between_migrations_cannot_commit(self):
        original = bootstrap_profile_migration.apply_in_transaction
        def try_writer(db):
            with closing(sqlite3.connect(self.path, timeout=0)) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    other.execute("UPDATE operations SET state='reserved' WHERE id='2'")
            original(db)
        with patch.object(bootstrap_profile_migration, "apply_in_transaction", try_writer):
            self.assertEqual(migrate_release(self.path, self.backups), "migrated")

    def test_empty_catalog_is_not_current(self):
        migrate_release(self.path, self.backups)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DELETE FROM bootstrap_profiles")
            db.commit()
            with self.assertRaisesRegex(RuntimeError, "missing or incorrect"):
                disposition(db)

    def test_pre_windows_variant_preserves_old_rows_and_backup(self):
        # The exact nullable column was not present in the 8463712 source.
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE bootstrap_sessions DROP COLUMN windows_public_key")
            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at) VALUES "
                       "('inv','gway-901','synthetic','2001-01-01T00:00:00+00:00')")
            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                       "VALUES ('session','synthetic','inv','gway-901','2001-01-01T00:00:00+00:00')")
            db.commit()
            before=projection(db)
            self.assertEqual(disposition(db), "legacy-pre-windows")
            report=schema_report(db)
            self.assertEqual(report["schema"], "legacy-pre-windows")
            self.assertNotIn("windows_public_key", report["bootstrap_known_columns"])
            self.assertNotIn("synthetic", str(report))
        self.assertEqual(migrate_release(self.path, self.backups), "migrated")
        with closing(sqlite3.connect(self.path)) as db:
            assert_migrated(self, db, before)
            self.assertEqual(db.execute("SELECT windows_public_key FROM bootstrap_sessions").fetchall(), [(None,)])
        with closing(sqlite3.connect(next(self.backups.iterdir()))) as backup:
            self.assertEqual(projection(backup), before)
            self.assertEqual(disposition(backup), "legacy-pre-windows")
        self.assertEqual(migrate_release(self.path, self.backups), "already_current")

    def test_pre_windows_000_rolls_back_if_later_step_fails(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE bootstrap_sessions DROP COLUMN windows_public_key")
            db.commit()
            before = projection(db)
        with patch.object(bootstrap_profile_migration, "apply_in_transaction",
                          side_effect=RuntimeError("synthetic 002 refusal")):
            with self.assertRaisesRegex(RuntimeError, "synthetic 002 refusal"):
                migrate_release(self.path, self.backups)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(disposition(db), "legacy-pre-windows")
            self.assertEqual(projection(db), before)

    def test_unexpected_shape_does_not_mutate_or_print_histories(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE bootstrap_sessions DROP COLUMN windows_public_key")
            db.execute("ALTER TABLE bootstrap_sessions ADD COLUMN unknown_private_name TEXT")
            db.commit()
            report=schema_report(db)
            self.assertEqual(report["schema"], "unrecognized")
            self.assertEqual(report["bootstrap_unknown_column_count"], 1)
            self.assertNotIn("unknown_private_name", str(report))
        before=self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "unexpected bootstrap"):
            migrate_release(self.path, self.backups)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_extra_trigger_and_generated_column_are_unrecognized(self):
        for variant in ("pre-windows-trigger", "full-generated"):
            with self.subTest(variant=variant):
                path = Path(self.temp.name) / (variant + ".sqlite3")
                shutil.copy(self.path, path)
                with closing(sqlite3.connect(path)) as db:
                    if variant == "pre-windows-trigger":
                        db.execute("ALTER TABLE bootstrap_sessions DROP COLUMN windows_public_key")
                        db.execute("CREATE TRIGGER local_bootstrap AFTER INSERT ON bootstrap_sessions BEGIN SELECT 1; END")
                    else:
                        db.execute("ALTER TABLE bootstrap_sessions ADD COLUMN generated_local TEXT GENERATED ALWAYS AS (device) VIRTUAL")
                    db.commit()
                    report = schema_report(db)
                    self.assertEqual(report["schema"], "unrecognized")
                    self.assertFalse(report["ready"])
                before = path.read_bytes()
                with self.assertRaisesRegex(RuntimeError, "unexpected bootstrap"):
                    migrate_release(path, self.backups)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(list(self.backups.iterdir()), [])

    def test_current_schema_still_checks_all_pending_work(self):
        migrate_release(self.path, self.backups)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at) VALUES "
                       "('inv','gway-901','synthetic','2099-01-01T00:00:00+00:00')")
            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                       "VALUES ('session','synthetic','inv','gway-901','2099-01-01T00:00:00+00:00')")
            db.commit()
            with self.assertRaisesRegex(RuntimeError, "live bootstrap"):
                ready(db, NOW)
            db.execute("UPDATE bootstrap_sessions SET revoked_at='2001' WHERE id='session'")
            db.execute("UPDATE operations SET state='reserved' WHERE id='2'")
            db.commit()
            with self.assertRaisesRegex(RuntimeError, "pending enrollment"):
                ready(db, NOW)
            db.execute("UPDATE operations SET state='committed' WHERE id='2'")
            db.execute("UPDATE provisioning_resets SET state='pending' WHERE id='past'")
            db.commit()
            with self.assertRaisesRegex(RuntimeError, "pending enrollment"):
                ready(db, NOW)

    def test_fence_is_persistent_exclusive_and_verified(self):
        parent = Path(self.temp.name) / "dropins"
        parent.mkdir(mode=0o700)
        path = parent / "90-enrollment-maintenance.conf"
        owner = parent.stat().st_uid
        arm_fence(path, owner)
        self.assertEqual(path.read_bytes(), FENCE_CONTENT)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        verify_fence(path, owner)
        with self.assertRaises(FileExistsError):
            arm_fence(path, owner)
        self.assertEqual(path.read_bytes(), FENCE_CONTENT)
        path.write_text("unexpected")
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            release_fence(path, owner)
        self.assertEqual(path.read_text(), "unexpected")
        path.write_bytes(FENCE_CONTENT)
        release_fence(path, owner)
        self.assertFalse(path.exists())

    def test_exact_installed_package_verification(self):
        source = Path(self.temp.name) / "source"
        dest = Path(self.temp.name) / "install"
        source.mkdir()
        (source / "example.py").write_text("VALUE = 1\n")
        shutil.copytree(source, dest)
        owner = dest.stat().st_uid
        verify_installed(source, dest, owner)
        (dest / "example.py").write_text("VALUE = 2\n")
        with self.assertRaisesRegex(RuntimeError, "differs"):
            verify_installed(source, dest, owner)
        shutil.copyfile(source / "example.py", dest / "example.py")
        (dest / "extra.py").write_text("VALUE = 3\n")
        with self.assertRaisesRegex(RuntimeError, "inventory differs"):
            verify_installed(source, dest, owner)

    def test_script_order_and_explicit_workflow_guard(self):
        script = ROOT / "scripts/watchtower-enrollment-maintenance.sh"
        workflow = (ROOT / ".github/workflows/watchtower-enrollment-migrate.yml").read_text()
        subprocess.run(["sh", "-n", str(script)], check=True)
        body = script.read_text()
        self.assertLess(body.index("operator_deploy_lock_acquire"), body.index('state="$(preflight check)"'))
        self.assertLess(body.index('state="$(preflight check)"'), body.index('sudo -n systemctl stop'))
        self.assertLess(body.index("stop_requested=true"), body.index("sudo -n systemctl stop"))
        self.assertLess(body.index('preflight arm-fence'), body.index("sudo -n systemctl stop"))
        self.assertLess(body.index('preflight verify-installed'), body.rindex('preflight release-fence'))
        self.assertLess(body.index('[ "$(preflight check)" = "$state" ]'), body.index("watchtower-enrollment-release-migration.yml"))
        self.assertLess(body.index('[ "$(preflight check)" = current ]'), body.index("watchtower-enrollment-refresh.yml"))
        self.assertIn('[ "$(preflight disposition || :)" = "$state" ]', body)
        self.assertIn('enrollment_maintenance_activation', body)
        self.assertIn('[ "$(preflight verify-installed)" = verified ]', body)
        self.assertIn("inputs.apply_migrations == true", workflow)
        self.assertIn("needs.admission.outputs.enrollment_migrate == 'true'", workflow)
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", workflow)
        self.assertNotIn("  push:", workflow)
        self.assertNotIn("gway-001", workflow)

    def run_shell(self, scenario):
        root = Path(self.temp.name) / scenario
        scripts = root / "scripts"
        bin_dir = root / "bin"
        scripts.mkdir(parents=True)
        bin_dir.mkdir()
        shutil.copyfile(ROOT / "scripts/watchtower-enrollment-maintenance.sh", scripts / "watchtower-enrollment-maintenance.sh")
        (scripts / "operator-deploy-lock.sh").write_text("operator_deploy_lock_acquire() { :; }\n")
        (root / "service").write_text("active")
        (root / "schema").write_text("current" if scenario == "current" else "legacy")
        if scenario.startswith("quarantine-"):
            (root / "schema").write_text("legacy-pre-windows")
        (root / "events").touch()
        if scenario == "empty-directory":
            (root / "source").mkdir()
            (root / "source" / "module.py").write_text("reviewed")
            shutil.copytree(root / "source", root / "live")
            (root / "live" / "private-directory").mkdir()
        fake = bin_dir / "fake"
        fake.write_text("#!" + sys.executable + "\n" + """import os, sys, signal
from pathlib import Path
root = Path(os.environ["FIXTURE_ROOT"])
scenario = root.name
command = Path(sys.argv[0]).name
args = sys.argv[1:]
def emit(event):
    with (root/"events").open("a") as log:
        print(event, file=log)
def schema(): return (root/"schema").read_text()
def state(): return (root/"service").read_text()
fence = root/"fence"
if command == "id":
    print("ubuntu" if args == ["-un"] else "1000")
elif command == "git":
    if args[0] == "rev-parse": print("a"*40)
    elif args[0] == "remote": print("https://github.com/arthexis/gway-remote.git")
elif command == "systemctl":
    if args[0] == "cat":
        # The real systemctl client reads a root-only drop-in directly.
        if fence.exists(): sys.exit(1)
        print("/usr/local/sbin/gway-remote-watchtower watchtower serve --host 127.0.0.1 --port 8788")
    elif args[0] == "show":
        if fence.exists():
            print("/etc/systemd/system/gway-remote-watchtower-enroll.service.d/90-enrollment-maintenance.conf")
    elif args[0] == "is-active":
        if "--quiet" not in args: print(state())
        sys.exit(0 if state() == "active" else 3)
elif command == "sudo":
    if args[1] == "systemctl":
        if args[2] == "cat":
            print("/usr/local/sbin/gway-remote-watchtower watchtower serve --host 127.0.0.1 --port 8788")
            if fence.exists():
                print("ConditionPathExists=!/etc/systemd/system/gway-remote-watchtower-enroll.service.d/90-enrollment-maintenance.conf")
        elif args[2] == "show":
            if fence.exists():
                print("/etc/systemd/system/gway-remote-watchtower-enroll.service.d/90-enrollment-maintenance.conf")
        elif args[2] == "stop":
            (root/"service").write_text("inactive")
            emit("stop")
            if scenario in ("term", "quarantine-term"):
                os.kill(os.getppid(), signal.SIGTERM)
            if scenario == "current-after-stop":
                (root/"schema").write_text("current")
        elif args[2] == "start":
            if fence.exists(): sys.exit(1)
            emit("start-old" if schema() == "legacy" else "start-current")
            (root/"service").write_text("active")
    elif args[1] == "/usr/bin/python3":
        mode = args[-1]
        if mode == "verify":
            assert fence.exists()
        elif mode in ("admitted", "starting", "complete"):
            assert args[-3] == "123" and args[-2] == "a"*64
            emit(mode)
            if mode == "admitted":
                fence.touch(exist_ok=False)
                emit("arm-fence")
            if mode == "starting":
                fence.unlink()
                emit("release-fence")
        elif mode == "quarantine-inventory":
            print("a"*64)
        elif mode == "inventory":
            if scenario == "empty-directory":
                sys.path.insert(0, os.environ["FIXTURE_REPO"])
                from gway_remote.enrollment_package import ticket
                print(ticket(root / "source", root / "live", os.getuid()))
                sys.exit(0)
            if scenario == "unknown": sys.exit(1)
            print("a"*64)
        elif args[-2] == "quarantine-exchange":
            assert fence.exists() and state() == "inactive" and mode == "a"*64
            emit("quarantine")
            print("verified")
        elif args[-2] == "exchange":
            assert fence.exists() and state() == "inactive" and mode == "a"*64
            if scenario == "changed": sys.exit(1)
            print("verified")
        elif mode == "arm-fence":
            fence.touch(exist_ok=False)
            emit("arm-fence")
            print("verified")
        elif mode == "verify-fence":
            if not fence.exists(): sys.exit(1)
            print("verified")
        elif mode == "release-fence":
            fence.unlink()
            emit("release-fence")
            print("verified")
        elif mode == "verify-installed":
            emit("verify-installed")
            print("verified")
        else:
            print(schema())
elif command == "ansible-playbook":
    if any("release-migration" in x for x in args):
        assert fence.exists() and state() == "inactive"
        emit("migration")
        if scenario == "failure":
            sys.exit(1)
        (root/"schema").write_text("current")
        if scenario == "power-loss":
            os.kill(os.getppid(), signal.SIGKILL)
    else:
        assert fence.exists() and state() == "inactive"
        emit("refresh")
""")
        fake.chmod(0o755)
        for name in ("git", "id", "systemctl", "sudo", "ansible-playbook"):
            (bin_dir / name).symlink_to(fake)
        result = subprocess.run(["sh", str(scripts / "watchtower-enrollment-maintenance.sh"), "a"*40],
            env={**os.environ, "PATH": str(bin_dir) + ":" + os.environ["PATH"],
                 "ENROLLMENT_QUARANTINE": "true" if scenario.startswith("quarantine-") else "false",
                 "GITHUB_RUN_ID": "123", "FIXTURE_REPO": str(ROOT), "FIXTURE_ROOT": str(root), "GITHUB_ACTIONS": "true",
                 "GITHUB_REPOSITORY": "arthexis/gway-remote", "GITHUB_EVENT_NAME": "workflow_dispatch",
                 "GITHUB_ACTOR": "arthexis", "GITHUB_TRIGGERING_ACTOR": "arthexis",
                 "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": "a"*40,
                 "GITHUB_WORKFLOW_REF": "arthexis/gway-remote/.github/workflows/watchtower-enrollment-migrate.yml@refs/heads/main"},
            capture_output=True, text=True, timeout=15)
        return result, (root / "events").read_text().splitlines(), (root / "service").read_text()

    def test_empty_directory_keeps_owner_active_before_fence_or_backup(self):
        result, events, state = self.run_shell("empty-directory")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unrecognized installed package", result.stderr)
        self.assertNotIn("private-directory", result.stderr)
        self.assertEqual((events, state), ([], "active"))
        root = Path(self.temp.name) / "empty-directory"
        self.assertFalse(list(root.glob(".enrollment-recovery-*")))

    def test_unknown_before_stop_and_change_after_stop(self):
        result, events, state = self.run_shell("unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((events, state), ([], "active"))
        result, events, state = self.run_shell("changed")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((events, state), (["arm-fence", "stop"], "inactive"))
        self.assertTrue((Path(self.temp.name) / "changed" / "fence").exists())

    def test_quarantine_precedes_sql_and_activation(self):
        result, events, state = self.run_shell("quarantine-ok")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, ["admitted", "arm-fence", "stop", "quarantine", "migration", "refresh",
                                  "verify-installed", "verify-installed", "starting", "release-fence", "start-current", "complete"])
        self.assertEqual(state, "active")

    def test_quarantine_never_restarts_legacy_owner(self):
        result, events, state = self.run_shell("quarantine-term")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((events, state), (["admitted", "arm-fence", "stop"], "inactive"))
        self.assertTrue((Path(self.temp.name) / "quarantine-term" / "fence").exists())

    def test_shell_current_still_verifies_reviewed_owner(self):
        result, events, state = self.run_shell("current")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, ["arm-fence", "stop", "refresh", "verify-installed", "verify-installed", "release-fence", "start-current"])
        self.assertEqual(state, "active")

    def test_shell_never_restarts_old_owner_against_current_schema(self):
        result, events, state = self.run_shell("current-after-stop")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, ["arm-fence", "stop"])
        self.assertEqual(state, "inactive")

    def test_shell_recovers_legacy_when_term_during_stop(self):
        result, events, state = self.run_shell("term")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, ["arm-fence", "stop", "release-fence", "start-old"])
        self.assertEqual(state, "active")

    def test_shell_fails_closed_if_migration_outcome_is_uncertain(self):
        result, events, state = self.run_shell("failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, ["arm-fence", "stop", "migration"])
        self.assertEqual(state, "inactive")

    def test_abrupt_loss_after_commit_keeps_persistent_boot_fence(self):
        result, events, state = self.run_shell("power-loss")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, ["arm-fence", "stop", "migration"])
        self.assertEqual(state, "inactive")
        root = Path(self.temp.name) / "power-loss"
        self.assertEqual((root / "schema").read_text(), "current")
        self.assertTrue((root / "fence").exists())

    def test_admission_only_protected_reviewed_main_and_explicit_input(self):
        authorize = runpy.run_path(str(ROOT / "scripts/authorize-backend-release.py"))["authorize"]
        sha, head = "a"*40, "b"*40
        env = dict(TARGET_SHA=sha, REQUESTED_SHA=sha, GITHUB_RUN_ATTEMPT="1",
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_REPOSITORY="arthexis/gway-remote", GITHUB_ACTOR="arthexis",
                   GITHUB_TRIGGERING_ACTOR="arthexis", REQUESTED_MODE="migrate-enrollment",
                   REQUESTED_MIGRATIONS="true",
                   GITHUB_WORKFLOW_REF="arthexis/gway-remote/.github/workflows/watchtower-enrollment-migrate.yml@refs/heads/main")
        rows = {
            "branches/main": {"protected": True, "commit": {"sha": sha}},
            f"commits/{sha}/pulls?per_page=100": [
                {"merge_commit_sha": sha, "merged_at": "yes", "base": {"ref": "main"}, "head": {"sha": head}}],
            f"git/commits/{sha}": {"tree": {"sha": "c"*40}},
            f"git/commits/{head}": {"tree": {"sha": "c"*40}},
            f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100": {
                "total_count": 1, "workflow_runs": [
                    {"head_sha": head, "event": "pull_request", "run_number": 1, "run_attempt": 1,
                     "status": "completed", "conclusion": "success"}]},
        }
        self.assertEqual(authorize(env, sha, rows.__getitem__), {
            "sha": sha, "attempt": "1", "deploy": "false",
            "watchtower_deploy": "false", "enrollment_migrate": "true"})
        inspect_env = {**env, "REQUESTED_MODE": "inspect-enrollment",
                       "REQUESTED_MIGRATIONS": "false", "REQUESTED_INSPECTION": "true"}
        self.assertEqual(authorize(inspect_env, sha, rows.__getitem__), {
            "sha": sha, "attempt": "1", "deploy": "false",
            "watchtower_deploy": "false", "enrollment_inspect": "true"})
        for contradictory in ({**inspect_env, "REQUESTED_MIGRATIONS": "true"},
                              {**env, "REQUESTED_INSPECTION": "true"}):
            with self.assertRaises(ValueError):
                authorize(contradictory, sha, rows.__getitem__)
        for key, bad in (("REQUESTED_MIGRATIONS", "false"), ("GITHUB_WORKFLOW_REF", "wrong"),
                         ("REQUESTED_SHA", head), ("GITHUB_ACTOR", "other")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                authorize({**env, key: bad}, sha, rows.__getitem__)
        with self.assertRaises(ValueError):
            authorize(env, sha, {**rows, "branches/main": {"protected": False,
                                                            "commit": {"sha": sha}}}.__getitem__)
