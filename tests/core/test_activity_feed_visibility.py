from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gway_remote.activity_feed import ActivityFeedStore


class ActivityVisibilityTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "feed.sqlite"
        self.now = datetime(2026, 11, 1, 12, 0, 0, 999999, tzinfo=timezone.utc)
        self.store = ActivityFeedStore(self.path, clock=lambda: self.now)
        self.index = 0

    def emit(self, kind, severity="info", *, producer="a", operation=None, at=None, node="gway-001"):
        self.index += 1
        data = dict(title="not policy", summary="test", category=kind.split(".")[0],
                    severity=severity, node=node)
        if operation:
            data["correlation_id"] = operation
        event = dict(specversion="1.0", source="/demo", type=kind, id=str(self.index),
                     time=(at or self.now).isoformat(), data=data)
        return self.store.append(event, producer=producer, allowed_source="/demo")[0]

    def ids(self):
        return [x["seq"] for x in self.store.list_after()["items"]]

    def test_delayed_receipt_and_both_cursors(self):
        self.emit("other.unknown")
        old = self.emit("agentops.accepted", at=self.now - timedelta(days=60))
        self.emit("agentops.finished")
        self.emit("fleet.contact_restored")
        self.emit("fleet.registration_removed", "warning")
        self.now += timedelta(days=1, microseconds=-1)
        page = self.store.list_after()
        self.assertEqual(page["items"][1]["visible_until"], "2026-11-02T12:00:00.999999Z")
        self.assertEqual(len(page["items"]), 5)
        self.now += timedelta(microseconds=1)
        self.assertEqual(self.ids(), [1, 5])
        for read, expected in ((self.store.list_after, [1, 5]), (self.store.list_recent, [5, 1])):
            first = read(limit=1)
            self.assertTrue(first["has_more"])
            self.assertEqual(first["next_cursor"], expected[0])
            key = "after" if expected[0] == 1 else "before"
            last = read(limit=1, **{key: first["next_cursor"]})
            self.assertFalse(last["has_more"])
            self.assertEqual(last["next_cursor"], expected[1])
        self.now -= timedelta(hours=1)
        self.assertEqual(self.ids(), [1, 5])
        self.assertEqual(self.store.get(2), old)
        self.assertFalse(self.store.append(old["event"], producer="a", allowed_source="/demo")[1])
        self.assertEqual(self.store.list_after(2, category="agentops")["next_cursor"], 2)

    def test_summary_cannot_hide_failure_or_cross_producers(self):
        self.emit("agentops.accepted", operation="x")
        self.emit("agentops.codex_failed", "error", operation="x")
        self.emit("agentops.accepted", producer="b", operation="x")
        self.emit("agentops.finished", operation="x")
        self.emit("agentops.finished", operation="x")
        self.assertEqual(self.ids(), [2, 3, 5])
        self.assertEqual(self.store.list_recent(before=4)["next_cursor"], 2)
        self.now += timedelta(days=2)
        self.assertEqual(self.ids(), [2])

    def test_verified_removal_starts_seven_days_at_resolution(self):
        self.emit("fleet.registration_removed", "warning", operation="r")
        self.now += timedelta(days=12)
        self.emit("fleet.registration_removal_verified", "success", operation="other")
        self.emit("fleet.registration_removal_verified", "success", operation="r", node="gway-002")
        self.assertNotIn("visible_until", self.store.list_after()["items"][0])
        self.emit("fleet.registration_removal_verified", "success", operation="r")
        self.now += timedelta(days=7, microseconds=-1)
        self.assertIn(1, self.ids())
        self.now += timedelta(microseconds=1)
        self.assertEqual(self.ids(), [])

    def test_stale_recovery_and_bounded_retention(self):
        self.emit("fleet.contact_unknown", "warning")
        self.emit("fleet.contact_restored", at=self.now - timedelta(hours=1))
        self.emit("fleet.registration_removed", "warning")
        self.now += timedelta(days=181)
        self.assertEqual(self.store.prune(limit=1), 1)
        self.assertEqual(self.store.prune(), 0)
        self.assertEqual(self.ids(), [1, 3])
        self.emit("fleet.contact_restored")
        self.assertEqual(self.store.prune(), 0)
        self.now += timedelta(days=1)
        self.store = ActivityFeedStore(self.path, clock=lambda: self.now)
        self.assertEqual(self.ids(), [3])
        self.assertEqual(self.store.prune(limit=1), 1)
        self.assertEqual(self.store.prune(), 0)
        self.assertEqual(self.ids(), [3])

    def test_deployment_summary_and_rollback(self):
        self.emit("deployment.started", operation="d")
        self.emit("deployment.failed", "error", operation="d")
        self.now += timedelta(hours=1)
        self.emit("deployment.verified", "success", operation="d")
        self.assertEqual(self.ids(), [2, 3])
        self.assertNotIn("visible_until", self.store.list_after()["items"][0])
        self.emit("deployment.rollback_verified", "success", operation="d")
        self.now += timedelta(days=7)
        self.assertEqual(self.ids(), [])
