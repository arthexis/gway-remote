"""Read-only cutover receipt checks using synthetic files, never the ABB host."""
import ast
import hashlib
import sqlite3
import subprocess
from unittest.mock import patch
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DiagnosticTest(unittest.TestCase):
    def setUp(self):
        # This exact script is sent via the existing fixed observation workflow.
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        function = next(node for node in parsed.body if isinstance(node, ast.FunctionDef)
                        and node.name == "read_diagnostic")
        namespace = dict(json=json, os=os, re=re, stat=stat)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<diagnostic>", "exec"), namespace)
        self.read = namespace["read_diagnostic"]

    def test_transition_milestones_report_partial_progress_and_refuse_redirects(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        function = next(node for node in parsed.body if isinstance(node, ast.FunctionDef)
                        and node.name == "transition_milestones")
        namespace = dict(stat=stat, re=re)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<milestones>", "exec"), namespace)
        read = namespace["transition_milestones"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            uid = os.getuid()
            def observe():
                return read(root, root_uid=uid, app_uid=uid)
            assert observe()["reserved"] is False
            attempt = root / "transition-v4"
            custody = attempt / "custody"
            work = custody / "pre-4.0"
            verified = work / "verified"
            for path in (attempt, custody, work, verified):
                path.mkdir(mode=0o700)
            for path in (attempt / "before.sqlite", work / "before.sha256",
                         work / "baseline.sqlite", verified / "archive.sqlite",
                         verified / "manifest.json"):
                path.write_text("private fixture content")
                path.chmod(0o600)
            observed = observe()
            assert observed["inventory"] and observed["baseline"] and observed["before_image"]
            assert not observed["candidate"] and not observed["prepared_receipt"]
            assert "private fixture" not in json.dumps(observed)
            (verified / "candidate.sqlite").symlink_to(work / "baseline.sqlite")
            assert observe() == {"state": "unavailable"}
            (verified / "candidate.sqlite").unlink()
            verified.chmod(0o755)
            assert observe() == {"state": "unavailable"}

    def test_prepared_evidence_compares_only_fixed_metadata(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        functions = [node for node in parsed.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("transition_milestones", "prepared_evidence")]
        namespace = dict(stat=stat, os=os, re=re, json=json, hashlib=hashlib, sqlite3=sqlite3)
        exec(compile(ast.Module(body=functions, type_ignores=[]), "<evidence>", "exec"), namespace)
        read = namespace["prepared_evidence"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            revision = "a" * 40
            uid = os.getuid()
            def observe():
                return read(root, revision, root_uid=uid, app_uid=uid)
            assert observe() == {"state": "not_prepared"}
            attempt = root / "transition-v4"
            work = attempt / "custody/pre-4.0"
            verified = work / "verified"
            prior = root / (revision + "-fixture")
            for path in (attempt, attempt / "custody", work, verified, prior):
                path.mkdir(mode=0o700)
            def write(path, content):
                path.write_text(content)
                path.chmod(0o600)
            def digest(path):
                return hashlib.sha256(path.read_bytes()).hexdigest()
            before = attempt / "before.sqlite"
            write(before, "before")
            write(prior / "before.sqlite3", "before")
            write(prior / "rolled-back.json", "{}")
            write(verified / "archive.sqlite", "archive")
            write(verified / "private-report.json", "private sentinel")
            write(verified / "manifest.json", json.dumps({
                "snapshot_sha256": digest(verified / "archive.sqlite"),
                "integrity": "ok", "foreign_key_errors": 0,
            }))
            candidate = verified / "candidate.sqlite"
            with sqlite3.connect(candidate) as db:
                db.execute("CREATE TABLE base_schemageneration(generation INTEGER)")
                db.execute("INSERT INTO base_schemageneration VALUES(4)")
            candidate.chmod(0o600)
            hashes = {p.name: digest(p) for p in verified.iterdir()}
            write(work / "prepared.json", json.dumps({"before": digest(before), "verified": hashes}))
            expected = {"state": "observed", "receipt_matches": True, "archive_matches": True,
                        "inventory_ok": True, "candidate_check": "ok", "snapshot_matches": True,
                        "rollback_image": "absent"}
            assert observe() == expected
            retry = root / ("transition-v4-retry-" + revision)
            attempt.rename(retry)
            assert observe() == expected
            work = retry / "custody/pre-4.0"
            verified = work / "verified"
            before = retry / "before.sqlite"
            candidate = verified / "candidate.sqlite"
            failed = prior / "db.sqlite3"
            failed.write_bytes(candidate.read_bytes())
            failed.chmod(0o600)
            assert observe() == {**expected, "rollback_image": "candidate"}
            write(verified / "private-report.json", "mismatch")
            assert observe()["receipt_matches"] is False
            assert "private sentinel" not in json.dumps(observe())
            candidate.unlink()
            candidate.symlink_to(before)
            assert observe() == {"state": "not_prepared"}

    def test_preparation_manager_only_reports_fixed_event_result(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        function = next(node for node in ast.parse(status).body if isinstance(node, ast.FunctionDef)
                        and node.name == "preparation_manager_outcome")
        namespace = dict(stat=stat, re=re, json=json, subprocess=subprocess)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<manager>", "exec"), namespace)
        read = namespace["preparation_manager_outcome"]
        unit = "arthexis-store-preparation.service"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            revision = "a" * 40
            record = root / (revision + "-fixture")
            record.mkdir(mode=0o700)
            receipt = record / "rolled-back.json"
            receipt.write_text("{}")
            receipt.chmod(0o600)
            events = [{"_PID": "77", "UNIT": unit, "MESSAGE": unit + ": Deactivated successfully."},
                      {"_PID": "1", "UNIT": unit, "MESSAGE": "private fixture"}]
            def observed():
                output = "\n".join(json.dumps(e) for e in events)
                with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output)):
                    return read(root, revision, root_uid=os.getuid())
            assert observed() == "no_terminal_event"
            events.append({"_PID": "1", "UNIT": unit, "MESSAGE": unit + ": Deactivated successfully."})
            assert observed() == "successful_exit"
            events.append({"_PID": "1", "UNIT": unit, "UNIT_RESULT": "oom-kill"})
            assert observed() == "failed"

    def test_writer_inventory_does_not_export_process_identity(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        function = next(node for node in ast.parse(status).body if isinstance(node, ast.FunctionDef)
                        and node.name == "writer_inventory")
        namespace = dict(stat=stat, os=os)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<writer>", "exec"), namespace)
        read = namespace["writer_inventory"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "db"
            db.write_text("synthetic database")
            proc = root / "proc"
            process = proc / "123"
            (process / "fd").mkdir(parents=True)
            (process / "fdinfo").mkdir()
            (process / "cgroup").write_text("0::/app.slice/arthexis.service")
            (process / "fd/6").symlink_to(db)
            (process / "fdinfo/6").write_text("flags:\t02\n")
            evidence = read(db, proc, app_uid=os.getuid())
            assert evidence == {"state": "observed", "holders": {"web_write": 1}}
            assert "123" not in json.dumps(evidence)
            (process / "fdinfo/6").write_text("flags:\t00\n")
            assert read(db, proc, app_uid=os.getuid())["holders"] == {"web_read": 1}

    def test_historical_writer_starts_count_only_fixed_units(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        parsed = ast.parse(status)
        functions = [node for node in parsed.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("transition_milestones", "writer_starts_during_preparation")]
        namespace = dict(stat=stat, os=os, re=re, json=json, subprocess=subprocess)
        exec(compile(ast.Module(body=functions, type_ignores=[]), "<starts>", "exec"), namespace)
        read = namespace["writer_starts_during_preparation"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            revision = "a" * 40
            path = root / ("transition-v4-retry-" + revision)
            path.mkdir(mode=0o700)
            before = path / "before.sqlite"
            before.write_text("before")
            before.chmod(0o400)
            os.utime(before, (100, 100))
            record = root / (revision + "-fixture")
            record.mkdir(mode=0o700)
            receipt = record / "rolled-back.json"
            receipt.write_text("{}")
            receipt.chmod(0o600)
            os.utime(receipt, (150, 150))
            events = [{"_PID": "1", "UNIT": "arthexis.service", "JOB_TYPE": "start", "JOB_RESULT": "done"},
                      {"_PID": "1", "UNIT": "arthexis-mail.service", "JOB_TYPE": "start", "JOB_RESULT": "failed"},
                      {"_PID": "1", "UNIT": "private-unrelated.service", "JOB_TYPE": "start", "JOB_RESULT": "done"}]
            output = "\n".join(json.dumps(row) for row in events)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output)):
                assert read(root, revision, root_uid=os.getuid(), app_uid=os.getuid()) == {
                    "state": "observed", "starts": {"web": 1}}

    def test_only_exact_private_fixed_record_is_returned(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "diagnostic"
            assert self.read(path, owner=os.getuid()) is None
            good = {"schema": 1, "revision": "a" * 40, "reason": "writer_units_active"}
            path.write_text(json.dumps(good))
            path.chmod(0o600)
            assert self.read(path, owner=os.getuid()) == ("a" * 40, "writer_units_active")
            for reason in ("writer_reservation_unavailable", "foreign_store_handle", "store_identity",
                           "reservation_lost", "snapshot_space", "candidate_mismatch"):
                path.write_text(json.dumps({**good, "reason": reason}))
                assert self.read(path, owner=os.getuid()) == ("a" * 40, reason)
            path.write_text(json.dumps(good))
            assert self.read(path, owner=os.getuid() + 1) == "unavailable"
            path.chmod(0o644)
            assert self.read(path, owner=os.getuid()) == "unavailable"
            path.chmod(0o600)
            for bad in ({**good, "reason": "unreviewed"}, {**good, "extra": "not-exported"},
                        {**good, "revision": "x" * 40}, {**good, "reason": []}):
                path.write_text(json.dumps(bad))
                assert self.read(path, owner=os.getuid()) == "unavailable"
            path.write_text("a" * 4097)
            assert self.read(path, owner=os.getuid()) == "unavailable"
            path.unlink()
            target = Path(work) / "other"
            target.write_text(json.dumps(good))
            target.chmod(0o600)
            path.symlink_to(target)
            assert self.read(path, owner=os.getuid()) == "unavailable"


    def test_ordinary_activation_receipt_is_bounded_and_sanitized(self):
        source = (ROOT / "scripts/arthexis-store-preflight.sh").read_text()
        status = source.split("<<'STATUS'\n", 1)[1].rsplit("\nSTATUS", 1)[0]
        node = next(n for n in ast.parse(status).body if isinstance(n, ast.FunctionDef)
                    and n.name == "ordinary_activation_evidence")
        namespace = dict(stat=stat, os=os, re=re, json=json)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<ordinary>", "exec"), namespace)
        read = namespace["ordinary_activation_evidence"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o700)
            revision = "a" * 40
            active = root / "releases" / revision / "source"
            backup = root / (revision + "-fixture")
            backup.mkdir(mode=0o700)
            record = {"previous": "private sentinel", "target": str(active),
                      "controller": {"source": "installed", "core": "2.16.3"}}
            custody = {"backup": str(backup / "before.sqlite3"), "evidence": str(backup)}
            def write(path, data):
                path.write_text(data)
                path.chmod(0o600)
            write(backup / "activated.json", json.dumps(record) + "\n" + json.dumps(custody))
            plan = dict(state="pending", changed=False, pending=1,
                        plan_sha256="b" * 64, database_sha256="c" * 64)
            applied = dict(state="migrated", changed=True, pending=0,
                           plan_sha256="d" * 64, database_sha256="e" * 64)
            verified = dict(applied, state="ready", changed=False)
            for name, report in (("plan", plan), ("applied", applied), ("verified", verified)):
                write(backup / ("migration-" + name + ".json"), json.dumps(report))
            def observe():
                return read(root, revision, active, root_uid=os.getuid())
            assert observe() == {"state": "observed", "controller": record["controller"],
                                 "planned_pending": 1, "remaining": 0,
                                 "migration_changed": True, "typed_receipts": True}
            assert "private sentinel" not in json.dumps(observe())
            assert "e" * 64 not in json.dumps(observe())
            assert read(root, "b"*40, active, root_uid=os.getuid()) == {"state": "unavailable"}
            bad = backup / "migration-verified.json"
            write(bad, json.dumps(dict(verified, plan_sha256="f" * 64)))
            assert observe() == {"state": "unavailable"}
            write(bad, json.dumps(verified))
            bad.chmod(0o644)
            assert observe() == {"state": "unavailable"}
            bad.unlink()
            bad.symlink_to(backup / "migration-applied.json")
            assert observe() == {"state": "unavailable"}
            del record["controller"]
            write(backup / "activated.json", json.dumps(record) + "\n" + json.dumps(custody))
            assert observe() == {"state": "legacy"}

if __name__ == "__main__":
    unittest.main()
