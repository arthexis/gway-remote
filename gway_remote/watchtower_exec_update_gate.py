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


# Literal capability marker: inspected in both sealed releases, never imported
# from an unselected runtime. Version 1 retains the legacy-only gate.
PROFILE_TRANSITION_CAPABILITY = 2


def configured_auxiliary_ledgers():
    from . import agentops_coordination as c
    result={}
    for name,config,database in (("coordination",c.CONFIG,c.DATABASE),
                                 ("coordination_canary",c.CANARY_CONFIG,c.CANARY_DATABASE)):
        if not os.path.lexists(config) and not os.path.lexists(database):
            continue
        cfg=c.load_config(config)
        ledger=c.Ledger(database,epoch=cfg["epoch"],members=cfg["members"],
            dispatch_retired=name=="coordination",
            external_enabled=cfg.get("external_repository_leases",False),
            quota_enabled=cfg.get("quota_probe_coordination",False),
            quota_scopes=cfg.get("quota_probe_scopes",[]))
        ledger._check()
        result[name]=ledger
    return result


class AuxiliaryFreezeError(ValueError):
    """An auxiliary freeze failed; the root stager must reconcile ownership."""


def transition_all(ledger, auxiliaries, operation, token, *, profile_aware=False, memory_forward=False):
    if memory_forward and (auxiliaries or not profile_aware):
        raise ValueError("memory forward requires primary-only profile transition")
    mode = {"profile_aware": profile_aware}
    if memory_forward:
        mode["memory_forward"] = True
    names=sorted(auxiliaries)
    # Separate SQLite transactions: check all ownership first, then acquire
    # auxiliary fences before the primary administrative execution fence.
    # The root stager compensates a confirmed pre-activation rejection after
    # verifying the original runtime and exact journal ownership.
    if operation=="freeze":
        ledger.transition_owner_status(token)
        for name in names:
            auxiliaries[name].transition_gate("owner",token)
        for name in names:
            try:
                auxiliaries[name].transition_gate("freeze",token)
            except Exception as exc:
                raise AuxiliaryFreezeError("auxiliary freeze incomplete") from exc
        report=ledger.freeze_for_legacy_transition(token, **mode)
    elif operation=="status":
        report=ledger.transition_status(token, **mode)
        for aux in auxiliaries.values():
            aux.transition_gate("status",token)
    elif operation=="owner":
        report=ledger.transition_owner_status(token)
        # Report bounded readiness before the stager creates a journal or
        # acquires the primary fence. This is advisory; each freeze still
        # checks ownership and readiness atomically under its own lock.
        aux_states={name: auxiliaries[name].transition_gate("owner",token)
                    for name in names}
        report["frozen"]=report["frozen"] or any(s["frozen"] for s in aux_states.values())
        report["auxiliary_not_ready"]=[name for name in names
                                       if aux_states[name]["ready"] is not True]
    elif operation=="thaw":
        # Validate all ownership before releasing any gate.
        gateway=ledger.transition_owner_status(token)
        for aux in auxiliaries.values():
            aux.transition_gate("owner",token)
        if gateway["frozen"]:
            status = ledger.transition_status(token, **mode)
            key = "memory_forward_ready" if memory_forward else ("profile_rollback_ready" if profile_aware else "legacy_rollback_ready")
            if not status[key]:
                raise RuntimeError("gateway transition evidence incomplete")
        for aux in auxiliaries.values():
            aux.transition_gate("thaw",token)
        if gateway["frozen"]:
            ledger.thaw_admission(token, **mode)
        report={"thawed":True}
    else:
        raise ValueError("invalid transition operation")
    return {**report,"auxiliary":names}


def reconcile_abandoned(execution, cutoff):
    """Operator recovery for abandoned claims abandoned by a proven prior
    gateway process generation. No submit, cancel, receipt deletion or
    credential substitution. The root caller establishes the cutoff.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone, timedelta
    from .watchtower_exec_transport import pinned_transport, TERMINAL_STATES, DormantRelay
    from .node_exec_contract import DEFAULT_MEMORY_BYTES, experimental_runtime_seconds, profile_wire_fields, validate_profile_memory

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
        rows = [dict(r) for r in db.execute(
            "SELECT r.*,p.profile,p.seconds,p.dispatch_allowed,p.memory_max_bytes FROM requests r "
            "LEFT JOIN request_runtime_profile p ON p.request_id=r.request_id "
            "WHERE r.state='dispatching' ORDER BY r.request_id LIMIT 65")]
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
            payload = {"operation": "result", "node": row["node"],
                       "request_id": row["request_id"], "cursor": 0}
            if row["profile"] is not None:
                if (row["dispatch_allowed"] != 0 or
                        experimental_runtime_seconds(row["profile"]) != row["seconds"]):
                    return "uncertain"
                memory = validate_profile_memory(row["seconds"], row["memory_max_bytes"])
                binding = {"profile": row["profile"], "seconds": row["seconds"]}
                if memory != DEFAULT_MEMORY_BYTES:
                    binding["memory_max_bytes"] = memory
                payload.update(operation="result_profile", **profile_wire_fields(binding))
            reply = transport.invoke(payload)
            if row["profile"] is not None and not DormantRelay._profile_reply(reply, row, binding):
                return "uncertain"
            if (type(reply) is not dict or reply.get("node") != row["node"]
                    or reply.get("request_id") != row["request_id"]):
                return "uncertain"
            state = reply.get("status")
            if state == "unknown" and row["profile"] is not None:
                return "uncertain"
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
        if db.execute("SELECT 1 FROM request_admission_gate").fetchone():
            raise RuntimeError("ledger transition changed during recovery")
        for row, state in zip(eligible, observations):
            current = db.execute(
                "SELECT r.*,p.profile,p.seconds,p.dispatch_allowed,p.memory_max_bytes FROM requests r "
                "LEFT JOIN request_runtime_profile p ON p.request_id=r.request_id "
                "WHERE r.request_id=?", (row["request_id"],)).fetchone()
            if current is None or dict(current) != row:
                counts["concurrently_reconciled"] += 1
                continue
            profiled = row["profile"] is not None
            # Full binding CAS under writer lock. Permit the terminal
            # receipt transition only inside this SQLite transaction.
            if profiled and state in TERMINAL_STATES:
                db.execute("UPDATE request_runtime_profile SET dispatch_allowed=1 WHERE request_id=?",
                           (row["request_id"],))
            db.execute("UPDATE requests SET state=?,updated_at=? WHERE request_id=?",
                       (state, datetime.now(timezone.utc).isoformat(), row["request_id"]))
            if profiled and state in TERMINAL_STATES:
                db.execute("UPDATE request_runtime_profile SET dispatch_allowed=0 WHERE request_id=?",
                           (row["request_id"],))
            counts[state] += 1
        remaining = db.execute("SELECT count(*) FROM requests WHERE state='dispatching'").fetchone()[0]
    return {"reconciled": dict(counts), "remaining_dispatching": remaining}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("freeze", "status", "owner", "thaw", "reconcile-abandoned"))
    parser.add_argument("token")
    parser.add_argument("--cutoff")
    parser.add_argument("--profile-aware", action="store_true")
    parser.add_argument("--primary-only", action="store_true")
    parser.add_argument("--memory-forward", action="store_true")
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
    memory_forward = getattr(args, "memory_forward", False)
    if memory_forward and (not getattr(args, "primary_only", False)
                           or not getattr(args, "profile_aware", False)
                           or args.operation not in ("freeze", "status", "thaw")):
        raise ValueError("memory forward requires primary-only profile transition")
    if getattr(args, "primary_only", False):
        if args.cutoff is not None:
            raise ValueError("primary-only transition cannot reconcile claims")
        if args.operation == "owner":
            return {**ledger.transition_owner_status(args.token), "auxiliary": []}
        if not getattr(args, "profile_aware", False) or args.operation not in ("freeze", "status", "thaw"):
            raise ValueError("primary-only requires a profile-aware transition")
        # Only the root stager selects this lane for the exact forward
        # memory ledger adoption. The existing primary ownership and drain
        # checks remain authoritative; unrelated coordination is untouched.
        return transition_all(ledger, {}, args.operation, args.token, profile_aware=True,
                              memory_forward=memory_forward)
    if args.operation == "reconcile-abandoned":
        from .node_exec_contract import validate_request_id
        from .watchtower_exec_service import load_service
        validate_request_id(args.token)
        if args.profile_aware:
            raise ValueError("recovery derives profile bindings from the ledger")
        if args.cutoff is None:
            raise ValueError("proven gateway generation cutoff required")
        if transition_all(ledger, configured_auxiliary_ledgers(), "owner", args.token)["frozen"]:
            raise RuntimeError("recovery requires an unfrozen preparation")
        result = reconcile_abandoned(load_service(), args.cutoff)
    else:
        if args.cutoff is not None:
            raise ValueError("cutoff is recovery-only")
        result = transition_all(ledger,configured_auxiliary_ledgers(),args.operation,args.token,
                                profile_aware=args.profile_aware)
    return result


if __name__ == "__main__":
    main()
