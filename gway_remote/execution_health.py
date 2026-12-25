"""Fresh, pinned execution health from existing Watchtower receipts.

Read-only: no SSH, new ledger, write or execution on inventory access.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import stat

MAX_AGE_SECONDS = 900
MAX_ROWS = 8192


def _pinned(execution):
    if (execution is None or execution.enabled is not True
            or execution.relay.enabled is not True):
        return {}
    transport = execution.relay.transport
    if hasattr(transport, "transports"):
        entries = transport.transports
        if type(entries) is not dict:
            return {}
    else:
        entries = {transport.node.node: transport}
    pins = {}
    for name, item in entries.items():
        try:
            pin = item.node
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        key = pin.host_key_sha256
        if (type(name) is str and name == pin.node and type(key) is str
                and len(key) == 64 and all(c in "0123456789abcdef" for c in key)):
            pins[name] = key
    return pins


def _rows(path):
    path = Path(path)
    parent, info = path.parent.lstat(), path.lstat()
    uid = os.geteuid()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid
            or parent.st_mode & 0o077 or not stat.S_ISREG(info.st_mode)
            or info.st_uid != uid or info.st_mode & 0o077
            or path.is_symlink()):
        raise PermissionError("untrusted request ledger")
    # mode=ro observes committed WAL records without creating or updating jobs.
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                         uri=True, timeout=2) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            "SELECT node,host_key_sha256,state,updated_at,'request_probe' FROM requests "
            "WHERE command IN ('hostname','id -un') "
            "ORDER BY updated_at DESC LIMIT ?", (MAX_ROWS,)
        ).fetchall()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='periodic_health_receipts'").fetchone():
            rows.extend(db.execute("SELECT node,host_key_sha256,state,updated_at,'periodic_probe' FROM periodic_health_receipts WHERE state != 'busy' ORDER BY updated_at DESC LIMIT ?", (MAX_ROWS,)).fetchall())
        return rows


def recent_probes(execution, *, now=None, include_success=False):
    """Aggregate only sanitized, recent terminal outcomes of known safe probes."""
    try:
        pins = _pinned(execution)
        if not pins:
            return {}
        now = datetime.now(timezone.utc) if now is None else now
        if not isinstance(now, datetime) or now.tzinfo is None:
            return {}
        rows = _rows(execution.ledger.path)
    except (AttributeError, TypeError, ValueError, OSError, sqlite3.Error):
        return {}

    latest = {}
    successes = {}
    for node, host_key, state, observed_at, source in rows:
        if type(node) is not str or pins.get(node) != host_key:
            continue
        try:
            at = datetime.fromisoformat(observed_at)
            age = (now - at).total_seconds()
        except (TypeError, ValueError, OverflowError):
            continue
        if at.tzinfo is None or not 0 <= age <= MAX_AGE_SECONDS:
            continue
        if state == "succeeded" and (node not in successes or at > successes[node]):
            successes[node] = at
        if node not in latest or at > latest[node][0]:
            latest[node] = (at, state, int(age), source)

    result = {}
    for name, (when, state, age, source) in latest.items():
        health = ("verified" if state == "succeeded" else
                  "degraded" if state in ("failed", "timed_out") else "unverified")
        item = {"execution_health": health}
        if state in ("succeeded", "failed", "timed_out"):
            item["last_health_probe"] = {
                "status": state, "observed_at": when.isoformat(),
                "age_seconds": age, "source": source, "scope": "node",
            }
        if include_success and name in successes:
            item["last_successful_probe_at"] = successes[name].isoformat()
        result[name] = item
    return result


def project_health(payload, execution):
    """Enrich admitted public data; never change admission or expose receipt data."""
    if type(payload) is dict and type(payload.get("node")) is str and "execute_available" in payload:
        row = dict(payload)
        if execution is not None:
            row = dict(_project(payload, recent_probes(execution, include_success=True), execution))
        detail = readiness(row, execution)
        row.pop("last_successful_probe_at", None)
        return {**row, "readiness": detail}
    if type(payload) is not dict or execution is None:
        return payload
    if type(payload.get("nodes")) is list:
        if not payload["nodes"]:
            return payload
        probes = recent_probes(execution)
        return {**payload, "nodes": [_project(row, probes, execution) for row in payload["nodes"]]}
    return payload


def _project(row, probes, execution):
    if type(row) is not dict or row.get("execute_available") is not True:
        return row
    check = getattr(execution, "_current_eligibility", None)
    if callable(check):
        try:
            check(row.get("node"))
        except (OSError, ValueError, PermissionError, KeyError, TypeError, AttributeError):
            return {**row, "execute_available": False, "execution_health": "unverified"}
    evidence = probes.get(row.get("node"))
    return {**row, **evidence} if evidence is not None else row


def readiness(row, execution, *, now=None):
    """Point-in-time inventory and gateway evidence. Never negotiate or execute."""
    now = now or datetime.now(timezone.utc)
    node = row["node"]
    eligible = row.get("execute_available") is True
    result = dict(
        assessed_at=now.isoformat(), connectivity=row.get("reachable", "unknown"),
        observed_at=row.get("observed_at"), identity_verified=row.get("identity_verified"),
        eligible=eligible, authorization="unknown", capacity="unknown",
        providers="unknown", maintenance="unknown", profiles=None,
        executor=row.get("execution_health", "unverified"),
        last_successful_probe_at=row.get("last_successful_probe_at"),
        status="unverified" if eligible else "ineligible",
    )
    try:
        age = (now - datetime.fromisoformat(result["observed_at"])).total_seconds()
        if not 0 <= age <= MAX_AGE_SECONDS:
            result["connectivity"] = "unknown"
    except (TypeError, ValueError, OverflowError):
        result["connectivity"] = "unknown"
    if not eligible:
        result["recommended_action"] = (
            "inspect_node_registration" if row.get("registered") is not True
            else "verify_node_identity" if row.get("identity_verified") is not True
            else "inspect_execution_eligibility")
        return result
    try:
        with execution.ledger.read_connection() as db:
            closed = db.execute("SELECT 1 FROM request_admission_gate LIMIT 1").fetchone()
            result["maintenance"] = "admission_closed" if closed else "admission_open"
            if closed:
                result["status"] = "blocked"
    except (sqlite3.Error, AttributeError, OSError, TypeError, ValueError):
        pass
    try:
        from .node_exec_profile_policy import allowed_profiles
        result["profiles"] = {"gateway_policy_only": sorted(allowed_profiles(node))}
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        pass
    if (result["maintenance"] == "admission_open" and result["executor"] == "verified"
            and result["connectivity"] == "reachable" and result["identity_verified"] is True
            and result["last_successful_probe_at"]):
        result["status"] = "recent_probe_passed"
    return result


def guidance(reason):
    """Only fixed public reasons; unknown delivery never implies safe replay."""
    actions = {
        "auth_scope": "renew_authorization",
        "current_eligibility": "inspect_node_capabilities",
        "pinned_transport": "inspect_node_capabilities",
        "bridge_dispatch": "inspect_request",
        "ssh_transport": "inspect_request",
        "worker_readiness": "inspect_request",
        "capacity_or_admission": "check_capacity_and_admission",
        "gateway_profile_not_enabled": "inspect_independent_gateway_policy",
        "node_profile_not_enabled": "inspect_independent_node_policy",
        "node_profile_unavailable": "inspect_node_profile_capabilities",
        "profile_capability_unavailable": "inspect_node_profile_capabilities",
        "profile_capability_invalid": "inspect_node_profile_capabilities",
        "profile_slot_capacity": "inspect_configured_slot_capacity",
        "profile_memory_capacity": "inspect_configured_memory_capacity",
        "memory_controller_unavailable": "inspect_memory_delegation",
        "weighted_slots_exhausted": "wait_for_capacity",
        "periodic_probe_reserve": "wait_for_periodic_probe",
        "aggregate_memory_exhausted": "wait_for_memory_capacity",
        "maintenance_admission_closed": "inspect_maintenance_gate",
        "history_capacity_exhausted": "inspect_execution_history",
        "capacity_exhausted": "wait_for_capacity",
        "dispatch_deadline_exhausted": "inspect_request",
        "inventory_unavailable": "inspect_node_registration",
        "deployment_unavailable": "inspect_deployment_status",
        "outcome_unknown": "inspect_request",
    }
    if not isinstance(reason, str) or reason not in actions:
        reason = "outcome_unknown"
    before = reason in {"auth_scope", "current_eligibility", "pinned_transport",
                        "inventory_unavailable", "capacity_or_admission", "capacity_exhausted",
                        "weighted_slots_exhausted", "periodic_probe_reserve", "aggregate_memory_exhausted",
                        "maintenance_admission_closed", "history_capacity_exhausted"}
    return {"status": "unavailable", "reason": reason,
            "dispatched": False if before else None, "retryable": False,
            "recommended_action": actions[reason]}


def observe_diagnostic(seconds):
    """Record gateway latency only, without any caller or target information."""
    import json
    import sys
    try:
        print("gway_reliability " + json.dumps({
            "kind": "diagnostic", "at": datetime.now(timezone.utc).isoformat(),
            "seconds": round(seconds, 6)}), file=sys.stderr, flush=True)
    except OSError:
        pass
