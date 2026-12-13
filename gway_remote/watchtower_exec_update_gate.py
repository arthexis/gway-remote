"""Explicit local Watchtower execution-ledger transition gate.

Run as the existing gateway service account from a verified immutable
runtime. No new authority, network calls, receipt rewrites, or service actions.
The caller must verify the selected release and service health before thaw.
"""
import argparse
import json
import os
import pwd
import sqlite3

from .watchtower_exec_transport import (DEFAULT_LEDGER, LegacyTransitionBlocked,
                                        RequestLedger, TransitionOwnershipMismatch)


def configured_auxiliary_ledgers():
    from . import agentops_coordination as c
    result={}
    for name,config,database in (("coordination",c.CONFIG,c.DATABASE),
                                 ("coordination_canary",c.CANARY_CONFIG,c.CANARY_DATABASE)):
        if not os.path.lexists(config) and not os.path.lexists(database):
            continue
        cfg=c.load_config(config)
        ledger=c.Ledger(database,epoch=cfg["epoch"],members=cfg["members"],
            external_enabled=cfg.get("external_repository_leases",False),
            quota_enabled=cfg.get("quota_probe_coordination",False),
            quota_scopes=cfg.get("quota_probe_scopes",[]))
        ledger._check()
        result[name]=ledger
    return result


class AuxiliaryFreezeError(ValueError):
    """An auxiliary ledger is not ready or acquisition failed."""


def freeze_all(ledger, auxiliaries, token):
    """Acquire auxiliary fences first; never strand a fresh gateway on refusal.

    The owner probes are advisory; each freeze rechecks readiness atomically.
    Resume with pre-existing same-token fences retains those fences on error.
    Unknown or interrupted compensation remains journal-owned for recovery.
    """
    ordered = [auxiliaries[name] for name in sorted(auxiliaries)]
    gateway = ledger.transition_owner_status(token)
    owners = [aux.transition_gate("owner", token) for aux in ordered]
    if any(owner["ready"] is not True for owner in owners):
        raise AuxiliaryFreezeError("auxiliary freeze incomplete")
    fresh = not gateway["frozen"] and not any(owner["frozen"] for owner in owners)
    try:
        for aux in ordered:
            try:
                aux.transition_gate("freeze", token)
            except Exception as exc:
                raise AuxiliaryFreezeError("auxiliary freeze incomplete") from exc
        # The global execution gate is acquired last, after both auxiliary
        # transactions have committed. No active claim is ever released here.
        return ledger.freeze_for_legacy_transition(token)
    except Exception:
        if fresh and ledger.transition_owner_status(token)["frozen"] is False:
            # Validate ownership of every ledger before compensating. A lost
            # gateway ACK or conflicting owner requires explicit recovery.
            acquired = [aux.transition_gate("owner", token) for aux in ordered]
            for aux, owner in reversed(list(zip(ordered, acquired))):
                if owner["frozen"]:
                    aux.transition_gate("thaw", token)
        raise


def transition_all(ledger, auxiliaries, operation, token):
    names=sorted(auxiliaries)
    if operation=="freeze":
        report=freeze_all(ledger, auxiliaries, token)
    elif operation=="status":
        report=ledger.transition_status(token)
        for aux in auxiliaries.values():
            aux.transition_gate("status",token)
    elif operation=="owner":
        report=ledger.transition_owner_status(token)
        aux_states=[aux.transition_gate("owner",token)["frozen"] for aux in auxiliaries.values()]
        report["frozen"]=report["frozen"] or any(aux_states)
    elif operation=="thaw":
        # Validate all ownership before releasing any gate.
        gateway=ledger.transition_owner_status(token)
        for aux in auxiliaries.values():
            aux.transition_gate("owner",token)
        for aux in auxiliaries.values():
            aux.transition_gate("thaw",token)
        if gateway["frozen"]:
            ledger.thaw_admission(token)
        report={"thawed":True}
    else:
        raise ValueError("invalid transition operation")
    return {**report,"auxiliary":names}


def reconcile_abandoned(execution, cutoff):
    """Operator recovery for legacy claims abandoned by a proven prior
    gateway process generation. No submit, cancel, receipt deletion or
    credential substitution. The root caller establishes the cutoff.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone, timedelta
    from .watchtower_exec_transport import pinned_transport, TERMINAL_STATES

    def timestamp(value):
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            raise ValueError("timestamp lacks timezone")
        return result

    boundary = timestamp(cutoff)
    if boundary > datetime.now(timezone.utc) - timedelta(seconds=60):
        raise ValueError("gateway generation cutoff is too recent")
    ledger = execution.ledger
    with ledger.connection() as db:
        if db.execute("SELECT 1 FROM request_admission_gate").fetchone():
            raise RuntimeError("cannot reconcile while gateway admission is fenced")
        if db.execute("SELECT 1 FROM request_runtime_profile").fetchone():
            raise RuntimeError("legacy recovery cannot classify profiled claims")
        rows = [dict(r) for r in db.execute(
            "SELECT request_id,node,host_key_sha256,updated_at,expires_at,command "
            "FROM requests WHERE state='dispatching' ORDER BY request_id LIMIT 65")]
    if len(rows) > 64:
        raise RuntimeError("too many abandoned claims for bounded recovery")
    eligible = [r for r in rows if timestamp(r["updated_at"]) < boundary
                and timestamp(r["expires_at"]) < boundary]

    def observe(row):
        # An unavailable read is not proof that the request failed or never ran.
        # The previous process generation is gone, so its dispatch ACK is
        # uncertain even when the node has already forgotten the receipt.
        if row["command"].startswith("deployment:"):
            return "uncertain"
        try:
            execution._current_eligibility(row["node"])
            transport = pinned_transport(execution.relay.transport, row["node"])
            if transport.node.host_key_sha256 != row["host_key_sha256"]:
                return "uncertain"
            reply = transport.invoke({"operation": "result", "node": row["node"],
                                      "request_id": row["request_id"], "cursor": 0})
            if (type(reply) is not dict or reply.get("node") != row["node"]
                    or reply.get("request_id") != row["request_id"]):
                return "uncertain"
            state = reply.get("status")
            if state in TERMINAL_STATES:
                return state
            if state in ("queued", "running"):
                return "dispatched"
        except Exception:
            # Deliberately report no private transport details or output.
            pass
        return "uncertain"

    with ThreadPoolExecutor(max_workers=3) as pool:
        observations = list(pool.map(observe, eligible))
    counts = Counter()
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if (db.execute("SELECT 1 FROM request_admission_gate").fetchone()
                or db.execute("SELECT 1 FROM request_runtime_profile").fetchone()):
            raise RuntimeError("ledger transition changed during recovery")
        for row, state in zip(eligible, observations):
            changed = db.execute(
                "UPDATE requests SET state=?,updated_at=? WHERE request_id=? "
                "AND state='dispatching' AND node=? AND host_key_sha256=? "
                "AND updated_at=? AND expires_at=? AND command=?",
                (state, datetime.now(timezone.utc).isoformat(), row["request_id"],
                 row["node"], row["host_key_sha256"], row["updated_at"],
                 row["expires_at"], row["command"])).rowcount
            counts[state if changed else "concurrently_reconciled"] += 1
        remaining = db.execute("SELECT count(*) FROM requests WHERE state='dispatching'").fetchone()[0]
    return {"reconciled": dict(counts), "remaining_dispatching": remaining}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("freeze", "status", "owner", "thaw", "reconcile-abandoned"))
    parser.add_argument("token")
    parser.add_argument("--cutoff")
    args = parser.parse_args()
    if args.operation == "reconcile-abandoned":
        print(json.dumps(run_operation(args), sort_keys=True))
        return
    try:
        result = run_operation(args)
    except Exception as exc:
        print(json.dumps(failure_report(exc), sort_keys=True))
        raise SystemExit(78) from None
    print(json.dumps(result, sort_keys=True))


def failure_report(exc):
    report = {"schema": "watchtower-gate-failure/v1", "reason": "helper_error"}
    if isinstance(exc, LegacyTransitionBlocked):
        report["reason"] = "drain_blocked"
        for key in ("dispatching", "profile_bindings", "periodic_inflight"):
            report[key] = min(exc.report[key], 999999999)
    elif isinstance(exc, TransitionOwnershipMismatch):
        report["reason"] = "owner_mismatch"
    elif isinstance(exc, AuxiliaryFreezeError):
        report["reason"] = "auxiliary_freeze_failed"
    elif isinstance(exc, PermissionError):
        report["reason"] = "permission_denied"
    elif isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", 0) & 0xff
        report["reason"] = ("ledger_busy" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                            else "ledger_error")
    return report


def run_operation(args):
    if os.geteuid() != pwd.getpwnam("gway-mcp-gateway").pw_uid or os.geteuid() == 0:
        raise PermissionError("existing gateway service account required")
    if not DEFAULT_LEDGER.is_file() or DEFAULT_LEDGER.is_symlink():
        raise RuntimeError("existing gateway ledger required")
    ledger = RequestLedger()
    if args.operation == "reconcile-abandoned":
        from .node_exec_contract import validate_request_id
        from .watchtower_exec_service import load_service
        validate_request_id(args.token)
        if args.cutoff is None:
            raise ValueError("proven gateway generation cutoff required")
        if transition_all(ledger, configured_auxiliary_ledgers(), "owner", args.token)["frozen"]:
            raise RuntimeError("recovery requires an unfrozen preparation")
        result = reconcile_abandoned(load_service(), args.cutoff)
    else:
        if args.cutoff is not None:
            raise ValueError("cutoff is recovery-only")
        result = transition_all(ledger,configured_auxiliary_ledgers(),args.operation,args.token)
    return result


if __name__ == "__main__":
    main()
