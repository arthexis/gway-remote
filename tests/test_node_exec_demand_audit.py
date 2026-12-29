"""Synthetic coverage for the owner-local demand audit."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from importlib.util import find_spec
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import node_exec_demand_audit as audit
from gway_remote.watchtower_exec_transport import RequestLedger


@unittest.skipUnless(find_spec("tree_sitter") and find_spec("tree_sitter_bash"),
                     "requires the optional demand-audit parser dependencies")
class DemandAuditTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "ledger.sqlite"
        self.ledger = RequestLedger(self.path)
        with self.ledger.connection():
            pass
        self.window = audit._bounds(date(2026, 12, 29), 2)

    def add(self, db, number, command, state="succeeded", at="2026-12-28T12:00:00+00:00"):
        db.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"{number:032x}", "private-node", "private-principal", "a" * 64, "b" * 64,
             command, at, state, at, at),
        )

    def run_report(self):
        with self.ledger.read_connection() as db:
            return audit.report(db, *self.window)

    def test_literal_sequence_and_closed_taxonomy(self):
        with self.ledger.connection() as db:
            for number in range(1, 6):
                self.add(db, number, "cd /private && git 'secret argument' && gh status")
            self.add(db, 6, "cat input | grep secret > output")
            self.add(db, 7, "test -f input && id || echo failure")
            self.add(db, 8, "ls '")
            self.add(db, 9, 'deployment:["service","revision"]')
            self.add(db, 10, "ls", at="2026-12-29T00:00:00+00:00")
            self.add(db, 11, "ls", at="2026-12-27T00:00:00+00:00")
        report = self.run_report()
        self.assertEqual(report["denominators"], {
            "requests": 10, "legacy_shell_candidates": 9, "deployment_marker_excluded": 1,
        })
        self.assertEqual(report["sequence_syntax"]["and_chain"], 5)
        self.assertEqual(report["sequence_syntax"]["mixed_conditional"], 1)
        self.assertEqual(report["features_overlap"]["pipeline"], 1)
        self.assertEqual(report["features_overlap"]["redirection"], 1)
        self.assertEqual(report["parser"]["parser_error"], 1)
        self.assertEqual(report["family_combinations"], [[["git", "gh"], 5]])
        for private in ("private-principal", "private-node", "secret argument", "/private",
                        f"{1:032x}"):
            self.assertNotIn(private, json.dumps(report))

    def test_window_uses_exact_utc_date_at_sub_millisecond_boundaries(self):
        with self.ledger.connection() as db:
            self.add(db, 1, "id", at="2026-12-26T23:59:59.999999+00:00")
            self.add(db, 2, "git status && gh status", at="2026-12-28T23:59:59.999999+00:00")
            self.add(db, 3, "id", at="2026-12-29T00:00:00.000000+00:00")
        report = self.run_report()
        self.assertEqual(report["denominators"]["requests"], 1)
        self.assertEqual(report["sequence_syntax"], {"and_chain": 1})

    def test_classifier_does_not_equate_syntax_to_execution(self):
        from gway_remote._node_exec_demand_classifier import analyze

        self.assertEqual(analyze("id; ls", "posix-sh").reducibility, "continue_candidate")
        self.assertEqual(analyze("set -e; id; ls", "posix-sh").reducibility,
                         "shell_or_manual_review")
        self.assertEqual(analyze("git 'x&&y' && ls", "posix-sh").steps, "2")
        self.assertEqual(analyze("cat <<EOF\nid; ls\nEOF", "posix-sh").steps, "unknown")
        self.assertEqual(analyze("sudo -n id && ls", "posix-sh").reducibility,
                         "shell_or_manual_review")

    def test_same_snapshot_across_keyset_pages_with_concurrent_commit(self):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA journal_mode=WAL")
        with self.ledger.connection() as db:
            for number in range(1, 5):
                self.add(db, number, "id")
        seen = []

        def replace_after_first_page(sql):
            if "FROM requests" in sql and "rowid>" in sql:
                seen.append(sql)
                if len(seen) == 2:
                    with sqlite3.connect(self.path) as writer:
                        writer.execute("UPDATE requests SET command='git status && gh status'")
                        self.add(writer, 5, "id")

        with patch.object(audit, "PAGE_ROWS", 2), self.ledger.read_connection() as db:
            db.set_trace_callback(replace_after_first_page)
            report = audit.report(db, *self.window)
        self.assertEqual(len(seen), 3)
        self.assertEqual(report["sequence_syntax"], {"single": 4})
        self.assertEqual(self.run_report()["denominators"]["requests"], 5)

    def test_unowned_or_unprotected_ledger_is_denied(self):
        for path in (self.path, self.path.parent):
            with self.subTest(path=path):
                mode = path.stat().st_mode & 0o777
                path.chmod(mode | 0o004)
                try:
                    with self.assertRaises(PermissionError):
                        self.run_report()
                finally:
                    path.chmod(mode)
        with patch("gway_remote.watchtower_exec_transport.os.geteuid", return_value=-1):
            with self.assertRaises(PermissionError):
                self.run_report()

    def test_read_only_does_not_modify_source_and_refuses_write_connection(self):
        with self.ledger.connection() as db:
            self.add(db, 1, "id")
            with self.assertRaises(ValueError):
                audit.report(db, *self.window)
        before = self.path.read_bytes()
        self.run_report()
        self.assertEqual(self.path.read_bytes(), before)

    def test_bounded_page_limit_fails_without_partial_json(self):
        with self.ledger.connection() as db:
            self.add(db, 1, "id")
            self.add(db, 2, "id")
            db.execute("UPDATE requests SET created_at='2000-01-02T12:00:00+00:00'")
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(audit, "MAX_ROWS", 1),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            code = audit.main(["--end-date", "2000-01-03", "--days", "2"],
                              ledger_factory=lambda: self.ledger)
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("no aggregate emitted", stderr.getvalue())
        with patch.object(audit, "MAX_ROWS", 2), redirect_stdout(stdout):
            self.assertEqual(audit.main(["--end-date", "2000-01-03", "--days", "2"],
                                        ledger_factory=lambda: self.ledger), 0)
        self.assertEqual(json.loads(stdout.getvalue())["denominators"]["requests"], 2)

    def test_payload_and_clock_bounds(self):
        with self.ledger.connection() as db:
            self.add(db, 1, "SECRET" * 10)
            self.add(db, 2, "id")
        with patch.object(audit, "MAX_COMMAND_BYTES", 4):
            report = self.run_report()
        self.assertEqual(report["parser"], {"command_limit": 1, "parsed": 1})
        self.assertNotIn("SECRET", json.dumps(report))
        times = iter((0, 100, 100, 100))
        with self.ledger.read_connection() as db, self.assertRaises(audit.AuditUnavailable):
            audit.report(db, *self.window, clock=lambda: next(times))

    def test_sqlite_step_budget_fails_closed(self):
        with self.ledger.connection() as db:
            for number in range(1, 400):
                self.add(db, number, "id")
        with patch.object(audit, "SQLITE_STEPS", 1000), self.assertRaises(audit.AuditUnavailable):
            self.run_report()

    def test_no_selector_for_paths_or_arbitrary_windows(self):
        with self.assertRaises(ValueError):
            audit._bounds(date(2026, 12, 29), 63)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            audit.main(["--end-date", "2026-12-29", "--ledger", "/secret"])

