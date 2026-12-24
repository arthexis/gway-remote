"""Verified durable evidence changes, not periodic duplicate surveys."""
import copy
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from gway_remote.github_health_watch import check, store_observation
class FakeAPI:
    def get(self, path):
        if "/pulls?" in path:
            return []
        if "/protection/required_status_checks" in path:
            return {"contexts": [], "checks": []}
        return {"workflow_runs": []}


class ObservationWrites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "health.db"
        self.t0 = "2026-12-24T10:00:00+00:00"
        self.t1 = "2026-12-24T10:10:00+00:00"
        self.t2 = "2026-12-24T11:01:00+00:00"
        self.t3 = "2026-12-24T11:02:00+00:00"
        self.addCleanup(patch.stopall)
        patch("gway_remote.github_health_feed.publish_transitions").start()

    def rows(self, *, blocker=False):
        return [{"name": "arthexis/gway-remote", "pr_evidence": [{
            "number": 42, "head_sha": "abc", "url": "https://example.invalid/42",
            "draft": False, "on_hold": False,
            "head_check": "failure" if blocker else "other",
            "required_check_verified": blocker,
            "review_blocked": blocker,
            "updated_at": "2026-12-24T09:00:00Z", "age_seconds": 3600
        }]}]

    def count(self):
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT count(*) FROM observations").fetchone()[0]

    def test_unchanged_survey_no_durable_page_change(self):
        rows = self.rows()
        store_observation(self.db, self.t0, rows)
        # A second real survey ages PRs but provides identical source evidence.
        with sqlite3.connect(self.db) as anchor:
            anchor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            original = self.db.read_bytes()
            rows[0]["pr_evidence"][0]["age_seconds"] += 600
            store_observation(self.db, self.t1, rows)
            wal = Path(str(self.db) + "-wal")
            self.assertEqual(wal.stat().st_size if wal.exists() else 0, 0)
            self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(self.count(), 1)
        rows[0]["pr_evidence"][0]["head_sha"] = "new"
        store_observation(self.db, self.t2, rows)
        self.assertEqual(self.count(), 2)

    def test_identical_failure_still_crosses_threshold_and_resolves(self):
        rows = self.rows(blocker=True)
        self.assertEqual(store_observation(self.db, self.t0, rows), [])
        self.assertEqual(store_observation(self.db, self.t1, rows), [])
        alerts = store_observation(self.db, self.t2, rows)
        self.assertEqual({a["category"] for a in alerts}, {"CI_FAILURE_STUCK", "REVIEW_BLOCKED"})
        self.assertEqual(self.count(), 1)
        with sqlite3.connect(self.db) as anchor:
            anchor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            store_observation(self.db, self.t3, rows)
            wal = Path(str(self.db) + "-wal")
            self.assertEqual(wal.stat().st_size if wal.exists() else 0, 0)
        fixed = self.rows(blocker=False)
        resolved = store_observation(self.db, "2026-12-24T11:03:00Z", fixed)
        self.assertEqual({a["state"] for a in resolved}, {"RESOLVED"})
        self.assertEqual(self.count(), 2)

    def test_legacy_history_preserved_and_unknown_age_not_smoothed(self):
        rows = self.rows()
        with sqlite3.connect(self.db) as c:
            c.execute("CREATE TABLE observations (completed_at TEXT NOT NULL, repository TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(completed_at, repository))")
            c.execute("INSERT INTO observations VALUES (?, ?, ?)", (self.t0, rows[0]["name"], json.dumps(rows[0])))
        self.assertEqual(store_observation(self.db, self.t1, copy.deepcopy(rows)), [])
        self.assertEqual(self.count(), 1)
        rows[0]["pr_evidence"][0]["age_seconds"] = None
        store_observation(self.db, self.t2, rows)
        self.assertEqual(self.count(), 2)
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_fresh_snapshot_without_persistent_duplicate_observation(self):
        target = Path(self.tmp.name) / "snapshot.json"
        now = datetime.now(timezone.utc)
        with patch("gway_remote.github_health_watch.datetime", wraps=datetime) as clock:
            clock.now.return_value = now - timedelta(minutes=5)
            first = check(FakeAPI(), self.db, target)
            count = self.count()
            clock.now.return_value = now
            second = check(FakeAPI(), self.db, target)
        self.assertNotEqual(first["completed_at"], second["completed_at"])
        self.assertEqual(json.loads(target.read_text())["completed_at"], second["completed_at"])
        self.assertEqual(self.count(), count)
