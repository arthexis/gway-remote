"""Bounded, sanitized, request-scoped execution failure receipts.

Advisory evidence in the existing private ledger; never a dispatch claim.
"""
from __future__ import annotations

import re
import sqlite3
import time

REQUEST_ID = re.compile(r"[0-9a-f]{32}\Z")
from .node_exec_contract import PROFILE_NEGOTIATION_STAGES
STAGES = frozenset(("auth_scope", "current_eligibility", "pinned_transport",
                    "bridge_dispatch", "ssh_transport", "worker_readiness")) | PROFILE_NEGOTIATION_STAGES
OUTCOMES = frozenset(("failure", "blocked", "unknown"))
TTL_SECONDS = 3600
MAX_ENTRIES = 512


class ExecutionStageError(PermissionError):
    """Safe stage marker; no underlying exception text is ever serialized."""

    def __init__(self, stage):
        if stage not in STAGES:
            raise ValueError("invalid diagnostic stage")
        super().__init__("execution denied")
        self.stage = stage


class ProfileNegotiationError(ExecutionStageError):
    """A typed, pre-reservation denial of this attempted profile negotiation."""

    def __init__(self, stage):
        if stage not in PROFILE_NEGOTIATION_STAGES:
            raise ValueError("invalid profile negotiation stage")
        super().__init__(stage)

    def receipt(self, node, request_id):
        # This attempt made no dispatch; an independently racing request ID
        # is still subject to normal owner-scoped receipt reconciliation.
        return {"node": node, "request_id": request_id, "status": "blocked",
                "reason": self.stage, "result_available": False,
                "attempt_dispatched": False}


class FailureReceipts:
    def __init__(self, ledger, *, clock=time.time):
        self.ledger = ledger
        self._clock = clock

    @staticmethod
    def _valid(request_id, principal):
        return (type(request_id) is str and REQUEST_ID.fullmatch(request_id)
                and type(principal) is str and 0 < len(principal) <= 256)

    def record(self, request_id, principal, stage, outcome="failure"):
        if (not self._valid(request_id, principal)
                or stage not in STAGES or outcome not in OUTCOMES):
            return False
        try:
            with self.ledger.connection(timeout=0.25) as db:
                db.execute("BEGIN IMMEDIATE")
                owner = db.execute("SELECT principal FROM requests WHERE request_id=?",
                                   (request_id,)).fetchone()
                if owner is not None and owner[0] != principal:
                    return False
                now = self._clock()
                db.execute("DELETE FROM execution_failure_receipts WHERE observed_at<=?",
                           (now - TTL_SECONDS,))
                row = db.execute("INSERT OR IGNORE INTO execution_failure_receipts "
                                 "VALUES (?,?,?,?,?)",
                                 (request_id, principal, stage, outcome, now))
                if row.rowcount != 1:
                    return False
                db.execute("DELETE FROM execution_failure_receipts WHERE rowid IN "
                           "(SELECT rowid FROM execution_failure_receipts "
                           "ORDER BY observed_at DESC,rowid DESC LIMIT -1 OFFSET ?)",
                           (MAX_ENTRIES,))
                return True
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            # Advisory evidence must never change the execution outcome.
            return False

    def inspect(self, request_id, principal):
        if not self._valid(request_id, principal):
            raise ValueError("invalid diagnostic identity")
        unknown = {"request_id": request_id, "status": "unknown"}
        try:
            with self.ledger.read_connection() as db:
                # Read both sources in one snapshot. No remote retrieval.
                db.execute("BEGIN")
                owned = db.execute("SELECT principal,state FROM requests WHERE request_id=?",
                                   (request_id,)).fetchone()
                if owned is not None and owned[0] != principal:
                    return unknown
                result = dict(unknown)
                if owned is not None:
                    from .watchtower_exec_transport import ALL_STATES
                    if owned[1] in ALL_STATES:
                        result["ledger_state"] = owned[1]
                if owned is not None and owned[1] == "failed" and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_runtime_rejection_detail'").fetchone():
                    from .node_exec_contract import PROFILE_ADMISSION_DETAILS
                    detail = db.execute("SELECT detail FROM request_runtime_rejection_detail WHERE request_id=?",
                                        (request_id,)).fetchone()
                    if detail is not None and detail[0] in PROFILE_ADMISSION_DETAILS:
                        result.update(status="failure", reason="capacity_or_admission", admission_detail=detail[0])
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='execution_failure_receipts'").fetchone():
                    return result
                row = db.execute("SELECT stage,outcome,observed_at "
                                 "FROM execution_failure_receipts "
                                 "WHERE request_id=? AND principal=?",
                                 (request_id, principal)).fetchone()
                if ("admission_detail" not in result and row is not None
                        and row[0] in STAGES and row[1] in OUTCOMES
                        and 0 <= self._clock() - row[2] < TTL_SECONDS):
                    result.update(stage=row[0], status=row[1])
                return result
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            return unknown


def reconciliation(state):
    """Derive advice only from the owner-filtered ledger, never a stale failure."""
    if state == "reserved":
        phase, action = "not_dispatched", "observe_reservation"
    elif state in ("dispatching", "uncertain"):
        phase, action = "delivery_unconfirmed", "node_result"
    elif state == "dispatched":
        phase, action = "delivery_confirmed", "node_result"
    elif state == "unknown":
        phase, action = "terminal_unknown", "review_evidence"
    elif state in ("succeeded", "failed", "timed_out", "cancelled"):
        phase, action = "terminal", "node_result"
    else:
        return None
    return {"phase": phase, "ledger_state": state, "recommended_action": action,
            "retryable": False}
