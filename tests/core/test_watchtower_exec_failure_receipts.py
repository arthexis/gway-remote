"""Execution failure receipts are bounded, principal-scoped and sanitized."""
import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from gway_remote.watchtower_exec_transport import RequestLedger
from concurrent.futures import ThreadPoolExecutor

from gway_remote.watchtower_exec_failure_receipts import FailureReceipts, ExecutionStageError, TTL_SECONDS


class FailureReceiptsTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = RequestLedger(Path(temp.name) / "requests.sqlite3")
        self.receipts = FailureReceipts(self.ledger, clock=lambda: self.now[0])
        self.request = "a" * 32

    def test_scope_is_principal_specific(self):
        self.assertTrue(self.receipts.record(self.request, "owner", "bridge_dispatch"))
        self.assertEqual(self.receipts.inspect(self.request, "owner"),
                         {"request_id": self.request, "status": "failure",
                          "stage": "bridge_dispatch"})
        self.assertEqual(self.receipts.inspect(self.request, "other")["status"], "unknown")

    def test_other_principal_cannot_overwrite_receipt(self):
        self.receipts.record(self.request, "owner", "pinned_transport")
        self.assertTrue(self.receipts.record(self.request, "other", "ssh_transport"))
        self.assertEqual(self.receipts.inspect(self.request, "owner")["stage"], "pinned_transport")

    def test_same_principal_retry_cannot_erase_failure_or_extend_ttl(self):
        self.receipts.record(self.request, "owner", "pinned_transport")
        self.now[0] += TTL_SECONDS - 50
        self.assertFalse(self.receipts.record(self.request, "owner", "bridge_dispatch", "unknown"))
        self.assertEqual(self.receipts.inspect(self.request, "owner")["stage"], "pinned_transport")
        self.now[0] += 51
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "unknown")

    def test_concurrent_writers_cannot_replace_first_receipt(self):
        def attempt(index):
            return self.receipts.record(self.request, "owner",
                                        "pinned_transport" if index % 2 else "current_eligibility")
        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(attempt, range(64)))
        self.assertEqual(sum(outcomes), 1)
        with self.ledger.read_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM execution_failure_receipts").fetchone()[0], 1)
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "failure")

    def test_expiry_is_unknown_not_success(self):
        self.receipts.record(self.request, "owner", "ssh_transport")
        self.now[0] += TTL_SECONDS + 1
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "unknown")

    def test_no_arbitrary_stage_or_secret_payload(self):
        self.assertFalse(self.receipts.record(self.request, "owner", "password=secret"))
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "unknown")

    def test_bounded_storage_evicts_oldest_receipt(self):
        for n in range(513):
            self.assertTrue(self.receipts.record(f"{n:032x}", "owner", "bridge_dispatch"))
        with self.ledger.read_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM execution_failure_receipts").fetchone()[0], 512)
        self.assertEqual(self.receipts.inspect(f"{0:032x}", "owner")["status"], "unknown")
        self.assertEqual(self.receipts.inspect(f"{512:032x}", "owner")["status"], "failure")

    def test_restart_read_only_and_owned_ledger_state(self):
        self.ledger.reserve(request_id=self.request, node="gway-001", command="true",
                            principal="owner", host_key_sha256="a"*64,
                            expires_at=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())
        self.assertFalse(self.receipts.record(self.request, "other", "ssh_transport"))
        self.assertTrue(self.receipts.record(self.request, "owner", "current_eligibility"))
        before = self.ledger.path.read_bytes()
        reopened = FailureReceipts(RequestLedger(self.ledger.path), clock=lambda: self.now[0])
        self.assertEqual(reopened.inspect(self.request, "owner")["ledger_state"], "reserved")
        self.assertEqual(reopened.inspect(self.request, "owner")["stage"], "current_eligibility")
        self.assertEqual(reopened.inspect(self.request, "other"), {"request_id":self.request,"status":"unknown"})
        self.assertEqual(self.ledger.path.read_bytes(), before)

    def test_missing_and_legacy_ledger_read_does_not_initialize(self):
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "unknown")
        self.assertFalse(self.ledger.path.exists())
        self.ledger.reserve(request_id=self.request, node="gway-001", command="true",
                            principal="owner", host_key_sha256="a"*64,
                            expires_at=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())
        with self.ledger.connection() as db:
            db.execute("DROP TABLE execution_failure_receipts")
        before = self.ledger.path.read_bytes()
        self.assertEqual(self.receipts.inspect(self.request, "owner")["ledger_state"], "reserved")
        self.assertEqual(self.ledger.path.read_bytes(), before)
        self.assertTrue(self.receipts.record(self.request, "owner", "current_eligibility"))
        self.assertEqual(self.receipts.inspect(self.request, "owner")["stage"], "current_eligibility")

    def test_origin_eligibility_denial_records_without_dispatch(self):
        from unittest.mock import Mock, patch
        from gway_remote.watchtower_exec_auth import AuthorizedExecution
        relay = Mock(enabled=True)
        execution = AuthorizedExecution(self.ledger, None, relay, enabled=True)
        principal = "a"*24
        with patch.object(execution, "_current_eligibility", side_effect=PermissionError("private")):
            with self.assertRaises(PermissionError):
                execution.exec(principal=principal, node="gway-001", command="true",
                               request_id=self.request)
        relay.dispatch.assert_not_called()
        outcome = FailureReceipts(self.ledger).inspect(self.request, principal)
        self.assertEqual(outcome["stage"], "current_eligibility")
        self.assertNotIn("ledger_state", outcome)
        self.assertNotIn("private", repr(outcome))

    def test_ledger_progress_is_separate_from_failure_observation(self):
        self.ledger.reserve(request_id=self.request, node="gway-001", command="true",
                            principal="owner", host_key_sha256="a"*64,
                            expires_at=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())
        self.assertTrue(self.ledger.claim_dispatch(self.request))
        self.ledger.mark_dispatched(self.request, confirmed=False)
        self.assertEqual(self.receipts.inspect(self.request, "owner"),
                         {"request_id": self.request, "status": "unknown", "ledger_state": "uncertain"})
        self.assertTrue(self.receipts.record(self.request, "owner", "worker_readiness"))
        self.ledger.record_result_state(self.request, "succeeded")
        self.assertEqual(self.receipts.inspect(self.request, "owner"),
                         {"request_id": self.request, "status": "failure",
                          "stage": "worker_readiness", "ledger_state": "succeeded"})

    def test_gateway_audit_is_correlated_and_redacted(self):
        import io
        import json
        from contextlib import redirect_stderr
        from gway_remote.mcp_bearer_gateway import Handler
        stream = io.StringIO()
        args = {"request_id": self.request, "command": "private command"}
        with redirect_stderr(stream):
            Handler._audit_execution(None, "node_exec", args, "received")
            Handler._audit_execution(None, "node_exec", args, "returned",
                                     {"request_id": self.request, "status": "uncertain", "stdout": "private"})
            Handler._audit_execution(None, "node_result", args, "returned",
                                     {"request_id": "b"*32, "status": "succeeded"})
            Handler._audit_execution(None, "node_exec", {"request_id": "invalid"}, "received")
        self.assertNotIn("private", stream.getvalue())
        events = [json.loads(line.split(" ", 1)[1]) for line in stream.getvalue().splitlines()]
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0], {"execution_request_id": self.request,
                                     "operation": "node_exec", "phase": "received"})
        self.assertEqual(events[1]["reported_state"], "uncertain")
        self.assertNotIn("reported_state", events[2])

    def test_stage_marker_only_accepts_known_origin(self):
        self.assertEqual(ExecutionStageError("pinned_transport").stage, "pinned_transport")
        with self.assertRaises(ValueError):
            ExecutionStageError("ssh_password")

    def test_invalid_request_id_fails_closed(self):
        with self.assertRaises(ValueError):
            self.receipts.inspect("invalid", "owner")

    def test_unknown_outcome_never_claims_failure(self):
        self.receipts.record(self.request, "owner", "bridge_dispatch", "unknown")
        self.assertEqual(self.receipts.inspect(self.request, "owner")["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
