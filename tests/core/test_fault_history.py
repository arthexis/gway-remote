import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import fault_history as history
from gway_remote import fault_retention as recorder


def record(cursor, ts=100, priority=3, **extra):
    return dict(MESSAGE="token=never-print", __CURSOR=cursor, _BOOT_ID="a"*32,
                __REALTIME_TIMESTAMP=str(ts), PRIORITY=str(priority), **extra)


def line(row):
    return json.dumps(row).encode() + b"\n"


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "export"
        self.source.mkdir()
        self.inventory = self.source / "inventory.json"
        self.snapshot = root / "snapshot.sqlite3"
        self.archive = root / "history.sqlite3"
        recorder.Store(self.snapshot).close()
        self.export([record("one", 200), record("routine", priority=6)],
                    [record("two"), record("one", 200)])

    def export(self, *parts):
        total = 0
        segments = []
        for index, rows in enumerate(parts, 1):
            raw = b"".join(line(row) for row in rows)
            stamps = [int(row["__REALTIME_TIMESTAMP"]) for row in rows]
            (self.source / f"{index:06}.jsonl").write_bytes(raw)
            segments.append(dict(offset=total, records=len(rows), min_us=min(stamps),
                                 max_us=max(stamps), sha256=hashlib.sha256(raw).hexdigest()))
            total += len(rows)
        self.data = dict(node=recorder.NODE, segments=segments, records=total,
                         segment_count=len(parts))
        self.pin_inventory()

    def pin_inventory(self):
        raw = json.dumps(self.data).encode()
        self.inventory.write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()

    def check(self, mode="plan"):
        result = history.run(mode, self.inventory, self.pin, self.snapshot, self.archive)
        self.assertNotIn("never-print", json.dumps(result))
        return result

    def contents(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.source.parent.rglob("*") if p.is_file()}

    def test_exact_readonly_reconciliation_and_replay(self):
        store = recorder.Store(self.snapshot)
        store.write(recorder.classify(record("one", 200)), now=1)
        store.close()
        before = self.contents()
        plan = self.check()
        self.assertEqual([plan[k] for k in ("records", "classified", "unclassified",
                         "duplicates", "already_live", "missing_live", "expired_missing",
                         "pending")], [4, 3, 1, 1, 1, 1, 1, 2])
        self.assertFalse(self.check("verify")["coverage_complete"])
        self.assertEqual(before, self.contents())
        result = self.check("import")
        self.assertEqual(result["imported"], 2)
        self.assertFalse(result["coverage_complete"])
        self.assertNotIn(b"never-print", self.archive.read_bytes())
        after = self.contents()
        self.assertEqual(before, {k: after[k] for k in before})
        self.assertEqual(self.check("import")["imported"], 0)
        verified = self.check("verify")
        self.assertTrue(verified["coverage_complete"])
        self.assertEqual(verified["archive_sha256"], plan["events_sha256"])
        self.assertEqual(verified["pending"], 0)
        self.assertEqual(verified["archive_integrity"], "ok")
        self.assertEqual(after, self.contents())

    def test_transaction_rollback_and_resume(self):
        original = sqlite3.connect

        class Interrupted(sqlite3.Connection):
            def executemany(self, sql, rows):
                super().executemany(sql, rows)
                if rows[0][1] == 100:
                    raise KeyboardInterrupt

        def connect(*args, **kwargs):
            return original(*args, factory=Interrupted, **kwargs)

        with patch.object(sqlite3, "connect", connect), self.assertRaises(KeyboardInterrupt):
            self.check("import")
        state = self.check("verify")
        self.assertEqual((state["checkpoint"], state["pending"]), (1, 1))
        self.assertFalse(state["coverage_complete"])
        self.assertEqual(self.check("import")["imported"], 1)
        self.assertTrue(self.check("verify")["coverage_complete"])

    def test_missing_truncated_malformed_or_changed(self):
        path = self.source / "000002.jsonl"
        path.unlink()
        self.assertIn("error", self.check("import"))
        for raw in (line(record("two"))[:-1], b'{"token":"never-print"}\n',
                    b'broken\n', line(record("two", PRIORITY_INVALID="x")),
                    line(dict(record("two"), MESSAGE=None)), b"x"*131073+b"\n"):
            path.write_bytes(raw)
            result = self.check("import")
            self.assertFalse(result["coverage_complete"])
            self.assertIn("error", result)
            self.assertFalse(self.archive.exists())

    def test_inventory_gap_and_checkpoint_binding(self):
        self.check("import")
        self.data["segments"][1]["offset"] += 1
        self.pin_inventory()
        self.assertEqual(self.check("verify")["error"], "invalid_segment_inventory")
        self.export([record("replacement")])
        self.assertEqual(self.check("import")["error"], "checkpoint_source")

    def test_capacity_refuses_partial_archive(self):
        with patch.object(history, "MAX_ROWS", 1):
            result = self.check("import")
            self.assertEqual(result["over_capacity"], 1)
            self.assertEqual(result["pending"], 2)
            self.assertFalse(self.archive.exists())
            self.assertFalse(self.check("verify")["coverage_complete"])

    def test_sqlite_damage_and_logical_tampering(self):
        self.check("import")
        db = sqlite3.connect(self.archive)
        with db:
            db.execute("UPDATE history SET detail='changed'")
        db.close()
        self.assertEqual(self.check("verify")["error"], "identity_conflict")
        self.archive.write_bytes(b"broken")
        self.assertFalse(self.check("verify")["coverage_complete"])

    def test_routine_only_and_duplicate_peak(self):
        self.export([record("routine", priority=6)])
        self.assertEqual(self.check("import")["imported"], 0)
        self.assertTrue(self.check("verify")["coverage_complete"])

    def test_rolling_peak_identity(self):
        peak = {"storage_io": {"peaks": {"gap_ms": {"value": 5000, "epoch": 1}}}}
        self.export([dict(record(c, ts, 6), MESSAGE=json.dumps(peak),
                          _SYSTEMD_USER_UNIT=recorder.MONITOR)
                     for c, ts in (("a", 1000000), ("b", 2000000))])
        self.assertEqual(self.check()["duplicates"], 1)
        self.assertEqual(self.check("import")["imported"], 1)

    def test_live_capacity_loss_blocks_claim_even_with_archive(self):
        store = recorder.Store(self.snapshot, limit=1)
        store.write(recorder.classify(record("one", 200)) +
                    recorder.classify(record("two")), now=1)
        store.close()
        self.assertEqual(self.check("import")["imported"], 2)
        result = self.check("verify")
        self.assertEqual(result["live_capacity_dropped"], 1)
        self.assertEqual(result["error"], "live_capacity_loss")
        self.assertFalse(result["coverage_complete"])

    def test_invalid_even_when_hash_matches(self):
        self.export([dict(record("one"), MESSAGE=None)])
        self.assertEqual(self.check()["invalid"], 1)
        self.assertIn("error", self.check("import"))
        self.assertFalse(self.archive.exists())

    def test_destination_cannot_be_snapshot(self):
        self.archive = self.snapshot
        before = self.contents()
        self.assertEqual(self.check("import")["error"], "unsafe_destination")
        self.assertEqual(before, self.contents())
