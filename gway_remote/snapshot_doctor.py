"""Bounded doctor projection for public inventory and inspection receipts only."""
import json
import re

from .mcp_node_inspect import _sanitize


OPTION = {"type": "boolean", "description": "Include doctor guidance from this same snapshot."}
MAX_BYTES = 262144


def options(arguments):
    if type(arguments) is not dict or type(arguments.get("doctor", False)) is not bool:
        raise ValueError("invalid doctor option")
    cleaned = dict(arguments)
    return cleaned.pop("doctor", False), cleaned


def _inspection(row):
    status = row.get("status")
    if status in ("pending", "unavailable"):
        request = row.get("request_id")
        if type(request) is str and re.fullmatch("[0-9a-f]{32}", request):
            return {"finding": status, "action": "node_result", "request_id": request}
        return {"finding": "unavailable", "action": "node_capabilities"}
    sections = row["sections"]
    if type(sections) is not dict or status not in ("ok", "partial"):
        raise ValueError("invalid inspection")
    failed = _sanitize("services", sections.get("services"))
    if failed:
        return {"finding": "failed_services", "action": "inspect_service_status",
                "failed_services": failed, "possibly_truncated": len(failed) == 16}
    if failed is None:
        return {"finding": "services_unknown", "action": "inspect_failed_services"}
    if status == "partial":
        return {"finding": "partial", "action": "review_missing_sections"}
    return {"finding": "no_failed_services_observed", "action": "none"}


def _inventory(row):
    ready = row.get("readiness", {})
    if type(ready) is not dict or type(row.get("execute_available")) is not bool:
        raise ValueError("invalid inventory")
    if row.get("registered") is False:
        return "unregistered", "inspect_node_registration"
    if row.get("identity_verified") is not True:
        return "identity_unverified", "verify_node_identity"
    if ready.get("maintenance") == "admission_closed":
        return "admission_closed", "inspect_maintenance"
    if ready.get("connectivity", row.get("reachable")) != "reachable":
        return "connectivity_unverified", "inspect_connectivity"
    if not row["execute_available"]:
        return "ineligible", "inspect_execution_eligibility"
    if ready.get("authorization") == "read_only":
        return "read_only", "check_authorization"
    if row.get("execution_health") == "degraded":
        return "probe_failed", "inspect_probe_evidence"
    if ready.get("status") == "recent_probe_passed":
        return "recent_probe_passed", "none"
    if not ready and row.get("execution_health") == "verified":
        return "probe_verified", "none"
    return "readiness_unknown", "inspect_probe_evidence" if ready else "node_capabilities"


def diagnose(payload):
    """Summarize evidence, never authorize a retry or treat a snapshot as a live grant."""
    if type(payload) is not dict:
        raise ValueError("invalid snapshot")
    rows = payload.get("nodes", [payload])
    if type(rows) is not list or len(rows) > 256:
        raise ValueError("invalid node list")
    if not rows:
        busy = payload.get("status") == "busy"
        return {"schema": 1, "nodes": [], "finding": "busy" if busy else "empty",
                "action": "check_capacity" if busy else "inspect_node_registration"}
    results = []
    seen = set()
    for row in rows:
        node = row.get("node") if type(row) is dict else None
        if (type(node) is not str or len(node) > 64 or node in seen
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", node)):
            raise ValueError("invalid node")
        seen.add(node)
        if "sections" in row:
            result = _inspection(row)
        else:
            finding, action = _inventory(row)
            result = {"finding": finding, "action": action}
        results.append({"node": node, **result})
    return {"schema": 1, "nodes": results,
            "attention": sum(item["action"] != "none" for item in results)}


def from_stream(stream):
    raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("snapshot too large")
    return diagnose(json.loads(raw))


def render(report):
    if not report["nodes"]:
        return report["finding"] + " -> " + report["action"]
    lines = []
    for item in report["nodes"]:
        detail = ", ".join(item.get("failed_services", [])) or item.get("request_id", "")
        lines.append(f'{item["node"]}  {item["finding"]}  {detail}  -> {item["action"]}')
    return "\n".join(lines)
