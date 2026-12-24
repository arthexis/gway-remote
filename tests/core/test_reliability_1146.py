"""Read-only readiness, recovery guidance and ledger coverage."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace
import unittest

from gway_remote.execution_health import guidance, readiness
from gway_remote.reliability_report import report


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE request_admission_gate(singleton INTEGER);
            CREATE TABLE requests(request_id, command, state, created_at, updated_at);
            CREATE TABLE request_runtime_rejection(request_id);
            CREATE TABLE request_runtime_expiry(request_id);
        """)
        self.service = SimpleNamespace(ledger=SimpleNamespace(
            read_connection=lambda: nullcontext(self.db)))
        self.row = dict(node="gway-001", identity_verified=True, reachable="reachable",
                        observed_at=self.now.isoformat(), execution_health="verified",
                        execute_available=True)

    def test_stale_or_gated_never_reports_recent_pass(self):
        self.row["last_successful_probe_at"] = self.now.isoformat()
        self.assertEqual(readiness(self.row, self.service)["status"], "recent_probe_passed")
        self.assertEqual(readiness(self.row, self.service, now=self.now + timedelta(hours=1))
                         ["connectivity"], "unknown")
        self.db.execute("INSERT INTO request_admission_gate VALUES(1)")
        blocked = readiness(self.row, self.service)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["authorization"], "unknown")
        self.assertEqual(blocked["capacity"], "unknown")

    def test_opaque_and_uncertain_never_advise_replay(self):
        for reason in ("ssh_transport", "worker_readiness", "path/secret", None):
            advice = guidance(reason)
            self.assertIsNone(advice["dispatched"])
            self.assertFalse(advice["retryable"])
            self.assertNotIn("secret", json.dumps(advice))
        self.assertFalse(guidance("auth_scope")["dispatched"])

    def test_window_exclusions_and_reviewed_denominators(self):
        end = self.now + timedelta(hours=1)
        for i, state in enumerate(("uncertain", "failed", "succeeded", "failed", "unknown")):
            stamp = (self.now if i < 4 else end).isoformat()
            self.db.execute("INSERT INTO requests VALUES(?,?,?,?,?)",
                            (i, "hostname" if i == 2 else "sensitive", state, stamp, stamp))
        self.db.execute("INSERT INTO request_runtime_rejection VALUES(3)")
        self.db.execute("PRAGMA query_only=ON")
        data = report(self.db, self.now, end, [
            json.dumps(dict(at=self.now.isoformat(), kind="diagnostic", seconds=t))
            for t in (5, 1, 3)] + [
                json.dumps(dict(at=self.now.isoformat(), kind="deployment", intervention=False))])
        self.assertEqual(data["ledger"]["indeterminate"], 1)
        self.assertEqual(data["ledger"]["unclassified_failure"], 1)
        self.assertEqual(data["ledger"]["admission_failures"], 1)
        self.assertEqual(data["diagnostic_latency"]["p50_seconds"], 3)
        self.assertEqual(data["diagnostic_latency"]["p95_seconds"], 5)
        self.assertEqual(data["reviewed"]["intervention"]["percent"], 0)
        self.assertIsNone(data["reviewed"]["success"]["percent"])
        self.assertNotIn("sensitive", json.dumps(data))

    def test_owner_baseline_requires_operator_and_omits_private_data(self):
        from gway_remote.reliability_report import owner_baseline
        from unittest.mock import Mock
        registry = Mock()
        registry.owner_execution_principal.side_effect = PermissionError("private")
        self.assertIsNone(owner_baseline(registry, "token", self.service))
        registry.owner_execution_principal.side_effect = None
        registry.owner_execution_principal.return_value = "private"
        result = owner_baseline(registry, "token", self.service)
        self.assertEqual(result["ledger"]["requests"], 0)
        self.assertNotIn("private", json.dumps(result))
