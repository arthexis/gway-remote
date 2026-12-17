"""One bounded refresh over existing owner and provider read admission."""
import json
import re
import secrets
import subprocess
import threading
from datetime import datetime, timezone

from .mcp_federated_catalog import route_provider_call
from .mcp_node_routing import selected_route
from .mcp_principal_admission import validate_principal, verify_admission

PLAN = "arthexis_observation_plan"
TOOL = "arthexis_observation_refresh"
NODE = "ocpp-abb-1"
SOURCE = "gway-001"
MAX_BYTES = 16384
_LOCK = threading.Lock()


def require(ok):
    if not ok:
        raise PermissionError("observation_refresh_denied")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def _decode(result):
    require(type(result) is dict and result.get("isError") is not True)
    content = result.get("content")
    require(type(content) is list and len(content) == 1)
    item = content[0]
    require(type(item) is dict and set(item) == {"type", "text"}
            and item["type"] == "text" and type(item["text"]) is str
            and len(item["text"].encode()) <= MAX_BYTES)
    value = json.loads(item["text"], object_pairs_hook=_pairs)
    require(type(value) is dict)
    if "structuredContent" in result:
        require(result["structuredContent"] == value)
    return value


def _hex(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value)


def _route(routes, name, arguments, wanted):
    require(name in routes)
    route, downstream = selected_route(routes[name], name, arguments)
    require(route[:5] == (*wanted, True))
    return downstream


def _call(federation, routes, name, args, scope, principal=None):
    return route_provider_call(routes, name, args, authorized_scope=scope,
                               invoke=federation.transport.invoke,
                               verified_principal=principal,
                               invoke_principal=federation.transport.invoke_principal)


def refresh(federation, name, arguments, routes, principal, read_principal):
    """Caller may supply only a local execution ID, never a task or receipt."""
    return _admitted_refresh(federation, name, arguments, routes, principal, read_principal)


def refresh_hint(federation, routes, hint, *, verifier, credential):
    """Private lifecycle adapter; a persisted hint is never an admission grant.

    Only a presently authenticated context may use this seam. Recheck both
    scopes using the existing verifier, never cache a bearer or reconstruct
    authorization from an owner ID. A stale event must not perform a read.
    """
    require(type(hint) is dict and set(hint) == {"execution_id", "expected_tail"}
            and type(hint["execution_id"]) is int and 0 < hint["execution_id"] <= 2**53-1
            and _hex(hint["expected_tail"], 64))
    principal = verify_admission(verifier, credential, "execute")
    read_principal = verify_admission(verifier, credential, "read")
    return _admitted_refresh(federation, "arthexis__" + TOOL,
                             {"node": NODE, "execution_id": hint["execution_id"]},
                             routes, principal, read_principal,
                             expected_tail=hint["expected_tail"])


def _admitted_refresh(federation, name, arguments, routes, principal, read_principal, *, expected_tail=None):
    validate_principal(principal)
    require(principal == read_principal and type(arguments) is dict
            and set(arguments) == {"node", "execution_id"} and arguments["node"] == NODE)
    downstream = _route(routes, name, arguments, (NODE, "arthexis", TOOL, "execute"))
    execution_id = downstream["execution_id"]
    require(type(execution_id) is int and 0 < execution_id <= 2**53-1)
    if not _LOCK.acquire(blocking=False):
        raise PermissionError("observation_refresh_busy")
    try:
        return _refresh(federation, name, arguments, routes, principal, execution_id, expected_tail=expected_tail)
    finally:
        _LOCK.release()


def _refresh(federation, name, arguments, routes, principal, execution_id, *, expected_tail=None):
    plan_name = "arthexis__" + PLAN
    _route(routes, plan_name, arguments, (NODE, "arthexis", PLAN, "read"))
    value = _decode(_call(federation, routes, plan_name, arguments, "read", principal))
    require(set(value) == {"plan"})
    plan = value["plan"]
    if plan is None:
        value = dict(outcome="not_due", execution_id=execution_id, sequence=None,
                     digest=None, replayed=False, provider_authority=False)
        return dict(content=[dict(type="text", text=json.dumps(value))],
                    structuredContent=value, isError=False)
    _validate_plan(plan, execution_id)
    if expected_tail is not None and plan["expected_tail"] != expected_tail:
        value = dict(outcome="stale_hint", execution_id=execution_id, sequence=None,
                     digest=None, replayed=False, provider_authority=False)
        return dict(content=[dict(type="text", text=json.dumps(value))],
                    structuredContent=value, isError=False)
    return _read_and_append(federation, name, arguments, routes, principal, plan)


def _validate_plan(plan, execution_id):
    require(type(plan) is dict and set(plan) == {"execution_id", "expected_tail", "node",
            "task_id", "repository", "operation", "timeout_seconds"})
    require(plan["execution_id"] == execution_id and plan["node"] == SOURCE
            and _hex(plan["expected_tail"], 64) and _hex(plan["task_id"], 32)
            and plan["operation"] == "agentops.task_status" and plan["timeout_seconds"] == 15
            and type(plan["repository"]) is str
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", plan["repository"]))


def _read_and_append(federation, name, arguments, routes, principal, plan):
    source_name = "agentops__task_status"
    source_args = {"node": SOURCE, "task_id": plan["task_id"]}
    _, source_routes = federation.discover_for_call(source_name, node=SOURCE)
    _route(source_routes, source_name, source_args, (SOURCE, "agentops", "task_status", "read"))
    availability, status = "observed", None
    try:
        result = _call(federation, source_routes, source_name, source_args, "read")
    except PermissionError:
        raise
    except (TimeoutError, subprocess.TimeoutExpired):
        availability = "unreachable"
    else:
        status = _decode(result)
    raw = _receipt_json(plan, availability, status)
    enriched = {**arguments, "expected_tail": plan["expected_tail"], "receipt_json": raw}
    return _call(federation, routes, name, enriched, "execute", principal)


def _receipt_json(plan, availability, status):
    if availability == "observed":
        require(status.get("task_id") == plan["task_id"]
                and status.get("compute_repository") == plan["repository"]
                and status.get("operation") == "compute")
        # Strip irrelevant raw data; preserve the complete producer proof for
        # the consumer's independent hash validation.
        keys = {"task_id", "compute_repository", "operation", "state", "stage",
                "updated_at", "pressure", "error", "policy", "compute_receipt",
                "compute_receipt_sha256", "compute_workspace", "launch_attempts",
                "worker_cpu_percent", "worker_memory_bytes", "deadline_seconds",
                "bytes_done", "files_done"}
        status = {key: val for key, val in status.items() if key in keys}
        if type(status.get("policy")) is dict:
            metrics = {"launch_attempts", "worker_cpu_percent", "worker_memory_bytes",
                       "deadline_seconds", "bytes_done", "files_done"}
            status["policy"] = {key: val for key, val in status["policy"].items() if key in metrics}
    receipt = dict(request_id=secrets.token_hex(16), node=SOURCE, task_id=plan["task_id"],
                   repository=plan["repository"], captured_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                   availability=availability, status=status)
    raw = json.dumps(receipt, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    require(len(raw) <= MAX_BYTES)
    return raw


def collector_receipt(plan):
    """Fixed local collector read; no OAuth identity or generic tool invocation.

    This is called only in the existing gway-001 node service account, from
    the reviewed owner-local collector. ABB independently admits the plan and
    append under its existing local OS trust and owner-epoch fence.
    """
    import os
    import pwd
    import socket

    from .mcp_installed_providers import discover_installed_providers
    from .mcp_source_stdio import SourceProtocolError, call_source_tool

    require(socket.gethostname().split(".")[0] == SOURCE
            and os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == "arthe")
    require(type(plan) is dict and type(plan.get("execution_id")) is int
            and 0 < plan["execution_id"] <= 2**53-1)
    _validate_plan(plan, plan["execution_id"])
    registrations = [r for r in discover_installed_providers()
                     if r.source_id == "agentops" and r.enabled]
    require(len(registrations) == 1)
    availability, status = "observed", None
    try:
        result = call_source_tool(
            registrations[0], "task_status", {"task_id": plan["task_id"]}, None,
            authorized_scope="read", live_catalog=True, expected_scope="read",
            timeout=15)
    except SourceProtocolError as exc:
        if exc.code != "provider_timeout":
            raise
        availability = "unreachable"
    else:
        status = _decode(result)
    return json.loads(_receipt_json(plan, availability, status))
