"""Watchtower maintenance package transition on isolated files only."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import enrollment_maintenance_preflight as maintenance
from gway_remote import enrollment_package as package

ROOT = Path(__file__).resolve().parents[2]
OLD = "8463712ebeb3b2ba366a5848fe2164755944c505"


class EnrollmentPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "module.py").write_bytes(b"reviewed")
        self.live = self.root / "gway_remote"
        shutil.copytree(self.source, self.live)
        self.owner = self.root.stat().st_uid
        self.extra = self.live / "retired.py"
        self.extra.write_bytes(b"obsolete")
        self.sha = hashlib.sha256(b"obsolete").hexdigest()
        known = patch.dict(package.RETIRED, {"retired.py": self.sha})
        known.start()
        self.addCleanup(known.stop)

    def test_inspection_reports_only_safe_siblings_and_fixed_error_counts(self):
        for name in ("private-one", "private-two"):
            (self.live / name).symlink_to(self.source)
        (self.live / "private-fifo").touch()
        (self.live / "private-fifo").chmod(0o664)
        os.mkfifo(self.live / "private-pipe")
        os.link(self.source / "module.py", self.root / "outside")
        # Checkout failure cannot be mistaken for a clean installation.
        report = package.inspect_inventory(self.source, self.live, self.owner)
        self.assertEqual(report["installed_inventory_errors"], {"checkout.hardlink": 1})
        self.assertIsNone(report["installed_extra_file_count"])
        (self.root / "outside").unlink()
        report = package.inspect_inventory(self.source, self.live, self.owner)
        self.assertEqual(report["installed_inventory_errors"], {
            "other.symlink": 2, "other.file_group_writable": 1, "other.special_file": 1})
        self.assertFalse(report["installed_inventory_complete"])
        self.assertFalse(report["installed_inventory_ready"])
        self.assertIsNone(report["installed_extra_file_count"])
        self.assertNotIn("installed_retired_sha256", report)
        self.assertEqual(report["observed_retired_sha256"], {"retired.py": self.sha})
        self.assertEqual(report["observed_extra_file_count"], 1)
        self.assertNotIn("private", json.dumps(report))
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)

    def test_inventory_diagnoses_parent_root_cache_and_read_failure(self):
        def inspect():
            return package.inspect_inventory(self.source, self.live, self.owner)

        self.assertTrue(inspect()["installed_inventory_ready"])
        self.assertTrue(inspect()["installed_inventory_complete"])
        self.root.chmod(0o770)
        self.assertEqual(inspect()["installed_inventory_errors"], {"parent.directory_group_writable": 1})
        self.root.chmod(0o700)
        alias = self.root / "private-alias"
        alias.symlink_to(self.live)
        result = package.inspect_inventory(self.source, alias, self.owner)
        self.assertEqual(result["installed_inventory_errors"], {"installed_root.root_alias": 1})
        cache = self.live / "__pycache__"
        cache.mkdir()
        cache.chmod(0o777)
        original = Path.read_bytes
        def read(path):
            if path == self.extra:
                raise PermissionError("private-error-text")
            return original(path)

        with patch.object(Path, "read_bytes", read):
            report = inspect()
            self.assertEqual(report["installed_inventory_errors"],
                             {"cache.directory_world_writable": 1, "retired.access_denied": 1})
            self.assertNotIn("private", json.dumps(report))
            self.assertNotIn("observed_retired_sha256", report)
            with self.assertRaises((OSError, RuntimeError)):
                package.ticket(self.source, self.live, self.owner)

    def test_rejected_matches_are_separate_and_cache_marker_is_explained(self):
        self.extra.chmod(0o664)
        cache = self.live / "__pycache__"
        cache.mkdir()
        for stem in ("retired", "module", "private"):
            path = cache / (stem + ".cpython-310.pyc")
            path.write_bytes(b"private-bytecode")
            path.chmod(0o664)
        before = self.extra.stat()
        report = package.inspect_inventory(self.source, self.live, self.owner)
        self.assertEqual(report["rejected_retired_match_sha256"], {"retired.py": self.sha})
        self.assertEqual(report["rejected_group_writable_counts"], {
            "retired_match": 1, "cache_retired_source": 1,
            "cache_reviewed_path": 1, "cache_unmatched_source": 1})
        self.assertEqual(report["observed_extra_file_count"], 0)
        self.assertEqual(report["observed_unknown_extra_count"], 1)
        self.assertEqual(report["observed_unknown_directory_count"], 1)
        self.assertEqual(report["observed_unknown_cache_directory_count"], 1)
        self.assertTrue(report["observed_retained_matches_checkout"])
        self.assertNotIn("observed_retired_sha256", report)
        self.assertNotIn("private", json.dumps(report))
        self.assertFalse(report["installed_inventory_ready"])
        self.assertFalse(report["installed_inventory_complete"])
        self.assertEqual(self.extra.stat(), before)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)

    def test_unmatched_or_linked_rejected_file_never_discloses_name_or_hash(self):
        self.extra.write_bytes(b"private-value")
        self.extra.chmod(0o664)
        for kind in ("retired_mismatch", "unsafe_or_changed"):
            if kind == "unsafe_or_changed":
                os.link(self.extra, self.root / "alias")
            report = package.inspect_inventory(self.source, self.live, self.owner)
            self.assertEqual(report["rejected_group_writable_counts"], {kind: 1})
            self.assertNotIn("retired.py", json.dumps(report))
            self.assertNotIn(hashlib.sha256(b"private-value").hexdigest(), json.dumps(report))
            self.assertNotIn("private", json.dumps(report))
            self.assertFalse(report["installed_inventory_ready"])

    def test_inspection_only_discloses_exact_reviewed_matches(self):
        (self.live / "private-key").write_bytes(b"private-value")
        before = self.live.stat().st_mtime_ns
        _, _, report = package.snapshot(self.source, self.live, self.owner)
        self.assertEqual(report["installed_retired_sha256"], {"retired.py": self.sha})
        self.assertEqual(report["installed_unknown_extra_count"], 1)
        self.assertFalse(report["installed_inventory_ready"])
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(before, self.live.stat().st_mtime_ns)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        self.extra.write_bytes(b"modified")
        report = package.snapshot(self.source, self.live, self.owner)[2]
        self.assertEqual(report["installed_unknown_extra_count"], 2)
        self.assertNotIn("retired.py", json.dumps(report))

    def test_empty_directory_blocks_inventory_and_invalidates_prior_ticket(self):
        token = package.ticket(self.source, self.live, self.owner)
        extra = self.live / "private-directory"
        extra.mkdir()
        before = self.live.stat().st_mtime_ns
        expected, actual, report = package.snapshot(self.source, self.live, self.owner)
        self.assertNotIn(extra.name, json.dumps(report))
        self.assertEqual(report["installed_unknown_directory_count"], 1)
        self.assertEqual(report["installed_unknown_extra_count"], 1)
        self.assertEqual(report["installed_extra_file_count"], 1)  # reviewed retired file
        self.assertFalse(report["installed_inventory_ready"])
        self.assertNotEqual(package.digest([expected, actual]), token)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        with self.assertRaises(RuntimeError):
            package.exchange(self.source, self.live, token, self.owner)
        self.assertEqual(before, self.live.stat().st_mtime_ns)
        self.assertTrue(extra.is_dir())
        self.assertFalse(list(self.root.glob(".enrollment-recovery-*")))
        self.extra.unlink()
        with self.assertRaisesRegex(RuntimeError, "inventory differs"):
            maintenance.verify_installed(self.source, self.live, self.owner)

    def test_only_protected_derived_caches_are_excluded(self):
        token = package.ticket(self.source, self.live, self.owner)
        cache = self.live / "__pycache__"
        cache.mkdir()
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        entry = cache / "module.cpython-312.pyc"
        entry.write_bytes(b"cache")
        self.assertEqual(package.ticket(self.source, self.live, self.owner), token)
        entry.chmod(0o666)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        entry.chmod(0o600)
        (cache / "empty").mkdir()
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)

    def test_preserves_original_and_rejects_drift(self):
        token = package.ticket(self.source, self.live, self.owner)
        self.extra.unlink()
        with self.assertRaises(RuntimeError):
            package.exchange(self.source, self.live, token, self.owner)
        self.extra.write_bytes(b"obsolete")
        original = self.live.stat().st_ino
        saved = package.exchange(self.source, self.live, token, self.owner)
        self.assertEqual(saved.stat().st_ino, original)
        self.assertEqual(saved.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((saved / "retired.py").read_bytes(), b"obsolete")
        self.assertFalse(self.extra.exists())
        maintenance.verify_installed(self.source, self.live, self.owner)
        self.assertEqual(package.ticket(self.source, saved, self.owner), token)

    def test_links_writable_and_changed_core_rejected(self):
        self.extra.chmod(0o666)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        self.extra.unlink()
        self.extra.symlink_to(self.source / "module.py")
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        self.extra.unlink()
        os.link(self.live / "module.py", self.extra)
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)
        self.extra.unlink()
        (self.live / "module.py").write_bytes(b"drift")
        with self.assertRaises(RuntimeError):
            package.ticket(self.source, self.live, self.owner)

    def test_historical_owner_and_release(self):
        if subprocess.run(["git", "cat-file", "-e", OLD], cwd=ROOT, capture_output=True).returncode:
            self.skipTest("requires historical commit in local clone")
        home = self.root / "historical"
        home.mkdir()
        archive = subprocess.check_output(["git", "archive", OLD, "gway_remote"], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-"], cwd=home, input=archive, check=True)
        subprocess.run([sys.executable, "-B", "-c", """
from pathlib import Path
import sqlite3
from gway_remote.watchtower_enrollment_ledger import Ledger
from gway_remote.watchtower_exec_eligibility import DDL
Ledger(Path("ledger"), network="10.0.0.0/24", gateway="10.0.0.1")
sqlite3.connect("ledger").executescript(DDL)
"""], cwd=home, check=True)
        old = home / "gway_remote"
        source = ROOT / "gway_remote"
        initial = package.snapshot(source, old, self.owner)[2]
        self.assertEqual(initial["installed_extra_file_count"], 4)
        self.assertTrue(initial["installed_inventory_ready"])
        for revision, name in (("b3860cc4", "android_rc_precreate"),
                               ("1309d10d", "github_read_mcp"),
                               ("98b391df", "github_workflows_mcp"),
                               ("597f5c1f", "simulator_exit_monitor"),
                               ("597f5c1f", "simulator_network"),
                               ("597f5c1f", "simulator_runner"),
                               ("7954f791", "agent_issue_repositories")):
            blob = subprocess.check_output(["git", "show", f"{revision}^:gway_remote/{name}.py"], cwd=ROOT)
            (old / f"{name}.py").write_bytes(blob)
        token = package.ticket(source, old, self.owner)
        saved = package.exchange(source, old, token, self.owner)
        self.assertEqual(package.snapshot(source, saved, self.owner)[2]["installed_extra_file_count"], 11)
        maintenance.verify_installed(source, old, self.owner)
        ledger = home / "ledger"
        with closing(sqlite3.connect(ledger)) as db:
            self.assertEqual(maintenance.disposition(db), "legacy-pre-windows")
        self.assertEqual(maintenance.migrate_release(ledger, home), "migrated")
        with closing(sqlite3.connect(ledger)) as db:
            self.assertEqual(maintenance.disposition(db), "current")
        with closing(sqlite3.connect(next(home.glob("enrollment-pre-*.sqlite3")))) as db:
            self.assertEqual(maintenance.disposition(db), "legacy-pre-windows")
