"""Exercise the explicit maintenance runner on disposable legacy ledgers."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gway_remote import enrollment_id_migration as migration
from gway_remote.watchtower_enrollment_ledger import EnrollmentFailure, Ledger
from tests.support.ledger_migration_1359 import assert_migrated, legacy_fixture, projection


class MigrationTests(unittest.TestCase):
    def source(self, policy):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        path = root / "source.sqlite"
        copies = root / "copies"
        copies.mkdir()
        with closing(sqlite3.connect(path)) as db:
            legacy_fixture(db, policy=policy)
        return path, copies

    def snapshot(self, path):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return projection(db), db.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()

    def test_migrate_restore_and_retry(self):
        for policy in (False, True):
            with self.subTest(policy=policy):
                path, copies = self.source(policy)
                before = self.snapshot(path)
                options = dict(network="192.0.2.0/24", gateway="192.0.2.1")
                with self.assertRaises(EnrollmentFailure):
                    Ledger(path, **options)
                self.assertEqual(self.snapshot(path), before)
                self.assertEqual(migration.migrate(path, copies), "migrated")
                saved, = copies.iterdir()
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.snapshot(saved), before)
                with closing(sqlite3.connect(path)) as db:
                    ids = assert_migrated(self, db, before[0])
                ledger = Ledger(path, **options)
                rows = {row["device"]: row for row in ledger.registration_status()}
                self.assertEqual(rows["gway-902"]["execution_hold"], policy)
                self.assertEqual(rows["gway-909"]["host_attestation"], "active")
                self.assertEqual(rows["gway-905"]["enrollment"], "revoked")
                migrated = self.snapshot(path)
                self.assertEqual(migration.migrate(path, copies), "already_current")
                self.assertEqual(list(copies.iterdir()), [saved])
                self.assertEqual(self.snapshot(path), migrated)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(assert_migrated(self, db, before[0]), ids)
                restored = path.with_name("restored.sqlite")
                with closing(sqlite3.connect(saved)) as src, closing(sqlite3.connect(restored)) as dst:
                    src.backup(dst)
                self.assertEqual(self.snapshot(restored), before)

    def test_interrupted_rebuild_rolls_back(self):
        for policy in (False, True):
            with self.subTest(policy=policy):
                path, copies = self.source(policy)
                before = self.snapshot(path)
                statements = migration._statements

                def interrupted(sql):
                    for statement in statements(sql):
                        yield statement
                        if "DROP TABLE devices;" in statement:
                            raise RuntimeError("synthetic interruption")

                with patch.object(migration, "_statements", interrupted):
                    with self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
                        migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)
                saved, = copies.iterdir()
                self.assertEqual(self.snapshot(saved), before)
                self.assertEqual(migration.migrate(path, copies), "migrated")

    def test_pending_work_defers_maintenance(self):
        for state in ("pending", "reserved", "config_written", "runtime_applied"):
            with self.subTest(state=state):
                path, copies = self.source(True)
                with closing(sqlite3.connect(path)) as db:
                    if state == "pending":
                        db.execute("UPDATE provisioning_resets SET state='pending',completed_at=NULL")
                    else:
                        db.execute("UPDATE operations SET state=? WHERE id='2'", (state,))
                    db.commit()
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "pending lifecycle"):
                    migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)

    def test_unexpected_source_schema_is_preserved(self):
        for column in ("id", "legacy_note"):
            with self.subTest(column=column):
                path, copies = self.source(False)
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"ALTER TABLE devices ADD COLUMN {column} TEXT DEFAULT 'keep'")
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "unexpected enrollment schema"):
                    migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)

    def test_unreviewed_local_ddl_is_preserved(self):
        for ddl in (
            "ALTER TABLE devices ADD COLUMN local_tag TEXT GENERATED ALWAYS AS (device || '-local') VIRTUAL",
            "CREATE INDEX local_operation ON devices(operation_id)",
            "CREATE TRIGGER local_audit AFTER UPDATE ON host_identities BEGIN SELECT 1; END",
            "CREATE INDEX local_hold ON execution_eligibility(enabled)",
        ):
            with self.subTest(ddl=ddl):
                path, copies = self.source(True)
                with closing(sqlite3.connect(path)) as db:
                    db.execute(ddl)
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "unexpected enrollment schema"):
                    migration.migrate(path, copies)
                self.assertEqual(self.snapshot(path), before)
                self.assertEqual(list(copies.iterdir()), [])

    def test_inline_unique_constraint_is_not_silently_lost(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "source.sqlite"
            with closing(sqlite3.connect(path)) as db:
                # The frozen fixture uses CREATE TABLE IF NOT EXISTS. Supply
                # one legacy table with an additional inline constraint.
                db.execute("""CREATE TABLE devices(
                    device TEXT PRIMARY KEY,
                    public_key TEXT NOT NULL UNIQUE,
                    address TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
                    operation_id TEXT NOT NULL UNIQUE
                )""")
                legacy_fixture(db, policy=True)
            before = self.snapshot(path)
            with self.assertRaisesRegex(RuntimeError, "unexpected enrollment schema"):
                migration.migrate(path, root)
            self.assertEqual(self.snapshot(path), before)


    def test_changed_inline_constraints_preserve_source(self):
        for constraint in ("CHECK(length(operation_id)>0)", "DEFAULT 'local'",
                           "REFERENCES operations(id)"):
            with self.subTest(constraint=constraint), TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "source.sqlite"
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"""CREATE TABLE devices(
                        device TEXT PRIMARY KEY,
                        public_key TEXT NOT NULL UNIQUE,
                        address TEXT NOT NULL UNIQUE,
                        state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
                        operation_id TEXT NOT NULL {constraint}
                    )""")
                    legacy_fixture(db, policy=True)
                before = self.snapshot(path)
                with self.assertRaisesRegex(RuntimeError, "unexpected enrollment schema definition"):
                    migration.migrate(path, root)
                self.assertEqual(self.snapshot(path), before)

    def test_read_only_preflight_and_stable_retry(self):
        from contextlib import redirect_stdout
        from io import StringIO

        for policy in (False, True):
            with self.subTest(policy=policy):
                path, copies = self.source(policy)
                for expected in ("legacy", "current", "current"):
                    before = path.read_bytes()
                    output = StringIO()
                    with redirect_stdout(output):
                        migration.main(["--ledger", str(path), "--check"])
                    self.assertEqual(output.getvalue().strip(), expected)
                    self.assertEqual(path.read_bytes(), before)
                    if expected == "legacy":
                        self.assertEqual(migration.migrate(path, copies), "migrated")
                        stable = self.snapshot(path)
                    else:
                        self.assertEqual(migration.migrate(path, copies), "already_current")
                        self.assertEqual(self.snapshot(path), stable)


class PreflightOrder(unittest.TestCase):
    def test_read_only_check_before_mcp_and_refresh_after_activation(self):
        root = Path(__file__).resolve().parents[2]
        shell = (root / "scripts/watchtower-auto-deploy.sh").read_text()
        commands = shell.replace(chr(92) + "\n", " ").splitlines()
        refresh = "ansible/playbooks/watchtower-enrollment-refresh.yml"
        guard = "ansible/playbooks/watchtower-enrollment-id-preflight.yml"

        def invocation(playbook):
            index, = [i for i, line in enumerate(commands)
                      if line.startswith("ansible-playbook ") and playbook in line]
            self.assertTrue(commands[index].endswith(f'"$tmp/source/{playbook}"'))
            self.assertNotIn("--tags", commands[index])
            return index

        preflight, apply = invocation(guard), invocation(refresh)
        activation = commands.index('watchtower_mcp_transaction "$tmp/source" "$sha"')
        notice = commands.index("watchtower_notice deploy-activated")
        self.assertLess(commands.index("set -eu"), preflight)
        self.assertLess(preflight, activation)
        self.assertLess(activation, notice)
        self.assertLess(notice, apply)
        checks = (root / guard).read_text().split("    - name: ")[1:]
        self.assertEqual(len(checks), 4)
        for task, module in zip(checks, ("stat", "assert", "command", "command")):
            self.assertIn(f"ansible.builtin.{module}:", task)
            self.assertNotIn("--apply", task)
            self.assertNotIn("ignore_errors", task)
        self.assertIn("enrollment_ledger_stat.stat.mode == '0600'", checks[1])
        self.assertIn("enrollment_ledger_stat.stat.pw_name == 'root'", checks[1])
        play = (root / refresh).read_text()
        self.assertLess(play.index("--check"), play.index("ansible.builtin.copy:"))
        for check in (checks[2], play.split("ansible.builtin.copy:")[0]):
            self.assertIn("gway_remote.enrollment_id_migration", check)
            self.assertIn("--check", check)
            self.assertIn("enrollment_schema_state.rc != 0", check)
            self.assertIn("enrollment_schema_state.stdout | trim != 'current'", check)
        for check in (checks[3], play.split("ansible.builtin.copy:")[0]):
            self.assertIn("gway_remote.bootstrap_profile_migration", check)
            self.assertIn("--check", check)
            self.assertIn("bootstrap_catalog_state.rc != 0", check)
            self.assertIn("bootstrap_catalog_state.stdout | trim != 'current'", check)
