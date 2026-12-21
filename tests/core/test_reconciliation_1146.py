"""Resume interrupted observations without dispatching a second command."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gway_remote.watchtower_exec_auth import AuthorizedExecution
from gway_remote.watchtower_exec_failure_receipts import FailureReceipts, reconciliation
from gway_remote.watchtower_exec_transport import RequestLedger, DormantRelay


class RestartTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "requests.sqlite3"
        self.rid = "d" * 32
        self.owner = "a" * 24
        self.transport = Mock()
        self.transport.node = SimpleNamespace(node="gway-001", host_key_sha256="b"*64)
        self.ledger = RequestLedger(self.path)
        self.ledger.reserve(request_id=self.rid, node="gway-001", command="hostname",
                            principal=self.owner, host_key_sha256="b"*64,
                            expires_at=(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())

    def poll(self, status, owner=None, **changes):
        ledger = RequestLedger(self.path)
        relay = DormantRelay(ledger, self.transport, enabled=True)
        service = AuthorizedExecution(ledger, None, relay, enabled=True)
        self.transport.invoke.return_value = dict(
            {"request_id": self.rid, "node": "gway-001", "status": status}, **changes)
        return service.result(principal=owner or self.owner, request_id=self.rid)

    def test_crash_and_late_ack_never_regress_or_replay(self):
        self.ledger.claim_dispatch(self.rid)
        self.assertEqual(self.poll("running")["status"], "running")
        self.assertEqual(self.ledger.get(self.rid)["state"], "dispatched")
        self.ledger.mark_dispatched(self.rid, confirmed=False)
        self.assertEqual(self.poll("succeeded")["status"], "succeeded")
        self.ledger.mark_dispatched(self.rid, confirmed=True)
        self.assertEqual(self.poll("queued")["status"], "succeeded")
        self.assertFalse(self.ledger.claim_dispatch(self.rid))
        self.assertEqual([c.args[0]["operation"] for c in self.transport.invoke.call_args_list],
                         ["result"] * 3)

    def test_uncertain_requires_bound_evidence(self):
        self.ledger.claim_dispatch(self.rid)
        self.ledger.mark_dispatched(self.rid, confirmed=False)
        with self.assertRaises(PermissionError):
            self.poll("running", owner="c"*24)
        self.transport.invoke.assert_not_called()
        self.assertEqual(self.poll("running", node="gway-002")["status"], "uncertain")
        self.assertEqual(self.poll("succeeded", request_id="e"*32)["status"], "uncertain")
        self.poll("queued")
        self.assertEqual(self.ledger.get(self.rid)["state"], "dispatched")
        self.poll("failed")
        self.transport.invoke.side_effect = OSError("private")
        self.assertEqual(self.poll("running")["status"], "failed")

    def test_diagnostic_does_not_disclose_foreign_or_override_terminal(self):
        receipts = FailureReceipts(self.ledger)
        self.assertIsNone(reconciliation(receipts.inspect(self.rid, "other").get("ledger_state")))
        self.assertEqual(reconciliation("reserved")["phase"], "not_dispatched")
        self.ledger.claim_dispatch(self.rid)
        receipts.record(self.rid, self.owner, "ssh_transport")
        self.ledger.record_result_state(self.rid, "unknown")
        observed = receipts.inspect(self.rid, self.owner)
        self.assertEqual(reconciliation(observed["ledger_state"])["phase"], "terminal_unknown")
        self.assertFalse(reconciliation("unknown")["retryable"])
        self.transport.invoke.assert_not_called()
