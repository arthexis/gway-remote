"""M3 B1: pure, non-executing shell-job contract.

A preview is informational, not approval or a dispatch capability. This module
imports no SSH, subprocess, os.system or execution service and makes no writes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re

SCHEMA_VERSION = 1
MAX_COMMAND_BYTES = 4096
PREVIEW_TTL_SECONDS = 60
WAIT_SECONDS = 10
MAX_OUTPUT_CHUNK = 16384
DEFAULT_LIMITS = {
    "wait_seconds": WAIT_SECONDS,
    "job_timeout_seconds": 60,
    "max_output_bytes": 1048576,
    "max_output_chunk_bytes": MAX_OUTPUT_CHUNK,
    "memory_max_bytes": 134217728,
    "tasks_max": 32,
    "concurrent_jobs_per_node": 1,
}
# Candidate profiles require independent, explicit gateway and node opt-in.
# The ordinary v1 operation and its 60-second default remain unchanged.
PROFILE_PROTOCOL_VERSION = 2
MEMORY_PROFILE_VERSION = 3
PROFILE_SLOT_COSTS = {"default": 1, "standard": 2, "extended": 3}
PROFILE_MEMORY_BYTES = {"standard": 512 * 2**20, "extended": 2**30}
DEFAULT_MEMORY_BYTES = DEFAULT_LIMITS["memory_max_bytes"]
MAX_PROFILE_MEMORY_CAPACITY = 2 * 2**30
PROFILE_SUBMIT_OPERATION = "submit_profile"
PROFILE_CAPABILITIES_OPERATION = "runtime_profiles"
PROFILE_POLICY = "/etc/gway-remote/experimental-runtime-profiles.json"
PROFILE_RPC_SECONDS = 15
# /mcp's deployed upstream inactivity budget is 35s. Keep experimental
# start replies below it; neither budget is a job runtime deadline.
PROFILE_START_BRIDGE_SECONDS = 32
PROFILE_START_WORK_SECONDS = 29
EXPERIMENTAL_RUNTIME_PROFILES = {"standard": 300, "extended": 900}
# Fixed evidence vocabulary: no exception text or resource inventory on the wire.
PROFILE_ADMISSION_DETAILS = frozenset({
    "node_profile_not_enabled", "maintenance_admission_closed",
    "memory_controller_unavailable", "weighted_slots_exhausted",
    "periodic_probe_reserve", "aggregate_memory_exhausted",
    "history_capacity_exhausted",
})
PROFILE_NEGOTIATION_STAGES = frozenset({
    "gateway_profile_not_enabled", "node_profile_not_enabled",
    "profile_capability_unavailable", "profile_capability_invalid",
    "node_profile_unavailable", "memory_controller_unavailable",
    "profile_slot_capacity", "profile_memory_capacity",
})
SYSTEMD_RUNTIME_MARGIN_SECONDS = 10
STALE_RUNTIME_MARGIN_SECONDS = 30
SYSTEMD_STOP_GRACE_SECONDS = 2
LAUNCH_ACK_SECONDS = 10
UNIT_PROBE_SECONDS = 5


def experimental_runtime_seconds(profile):
    if type(profile) is not str or profile not in EXPERIMENTAL_RUNTIME_PROFILES:
        raise ValueError("unsupported experimental runtime profile")
    return EXPERIMENTAL_RUNTIME_PROFILES[profile]


def profile_memory_bytes(profile):
    experimental_runtime_seconds(profile)
    return PROFILE_MEMORY_BYTES[profile]


def auto_candidates(runtime_seconds, memory_mib):
    """Ordered concrete profiles. None is the existing ordinary v1 contract."""
    if (type(runtime_seconds) is not int or runtime_seconds < 1
            or type(memory_mib) is not int or memory_mib < 1):
        raise ValueError("auto requires positive integer runtime and memory minima")
    memory = memory_mib * 2**20
    if runtime_seconds <= DEFAULT_LIMITS["job_timeout_seconds"] and memory <= DEFAULT_MEMORY_BYTES:
        return (None,)
    choices = tuple(name for name in ("standard", "extended")
                    if runtime_seconds <= experimental_runtime_seconds(name)
                    and memory <= profile_memory_bytes(name))
    if not choices:
        raise ValueError("requirements exceed supported profiles")
    return choices


def validate_profile_request(args):
    """Reject incomplete auto declarations and never ignore explicit requirements."""
    keys = {"min_runtime_seconds", "min_memory_mib"}
    if args.get("profile") == "auto":
        auto_candidates(args.get("min_runtime_seconds"), args.get("min_memory_mib"))
    elif keys.intersection(args):
        raise ValueError("resource minima require profile auto")
    elif "profile" in args:
        experimental_runtime_seconds(args["profile"])


def validate_profile_memory(seconds, memory):
    # v2 receipts retain the historical 128 MiB limit.
    expected = {300: PROFILE_MEMORY_BYTES["standard"], 900: PROFILE_MEMORY_BYTES["extended"]}
    if type(seconds) is not int or seconds not in expected or type(memory) is not int or memory not in (DEFAULT_MEMORY_BYTES, expected[seconds]):
        raise ValueError("invalid profile memory binding")
    return memory


def profile_wire_fields(binding):
    memory = binding.get("memory_max_bytes", DEFAULT_MEMORY_BYTES)
    fields = {"runtime_seconds": binding["seconds"], "profile_version": PROFILE_PROTOCOL_VERSION}
    if memory != DEFAULT_MEMORY_BYTES:
        fields.update(profile_version=MEMORY_PROFILE_VERSION, memory_max_bytes=memory)
    return fields


def runtime_drain_budget(seconds):
    if type(seconds) is not int or seconds not in (60, 300, 900):
        raise ValueError("unsupported runtime budget")
    # Independent administrative upper bound, including launch/reconcile margin.
    return seconds + 40


STATES = frozenset({"queued", "running", "succeeded", "failed", "cancelled", "timed_out", "unknown"})
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out", "unknown"})
TRANSITIONS = {
    "queued": frozenset({"running", "cancelled", "timed_out", "unknown"}),
    "running": frozenset({"succeeded", "failed", "cancelled", "timed_out", "unknown"}),
}
RELAY_ONLY_NODE = "ocpp-abb-1"
RELAY_ONLY_OPERATIONS = frozenset({"submit", "result", "cancel", "limits", "periodic_health_submit", "periodic_health_result",
                                   "feed_provision_status", "feed_provision_install"})
# ABB retains its relay-only boundary except for explicit deployment-only opt-ins.
# Only the existing root-console, feed-only credential delivery is admitted.
# ABB remains a restricted relay: opt in to installed providers and a maximum
# scope, not to the names of their tools. The owning node validates the live
# declaration again before invoking it. No generic execute grant for ABB.
ABB_PROVIDER_READ_OPERATIONS = frozenset({"provider_list", "provider_read"})
ABB_PROVIDER_GRANTS = {"ocpp": ("read", False), "arthexis": ("execute", True)}
ABB_ARTHEXIS_TRANSIENT_ERRORS = frozenset({"provider_unavailable", "provider_timeout"})


def abb_provider_scope_allowed(provider, tool, scope, *, owner_bound):
    if type(provider) is not str or type(tool) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", tool):
        return False
    grant = ABB_PROVIDER_GRANTS.get(provider)
    return (grant is not None and scope in ("read", "execute")
            and grant[1] is owner_bound
            and (scope == "read" or grant[0] == "execute"))


def abb_drive_registration(registration):
    if registration.source_id != "arthexis" or not registration.enabled:
        return False
    executable = ("/opt/arthexis/releases/" + registration.revision
                  + "/source/scripts/drive-provider-bridge.py")
    return (registration.executable == executable
            and registration.argv == (executable,) and registration.deployment is None)


def abb_provider_catalog_allowed(provider):
    """Apply provider-level scope ceilings to a fresh, authenticated catalog."""
    if type(provider) is not dict or type(provider.get("provider")) is not str:
        return False
    grant = ABB_PROVIDER_GRANTS.get(provider["provider"])
    tools = provider.get("tools")
    if grant is None or type(tools) is not list or len(tools) > 64:
        return False
    if provider.get("status") == "unavailable":
        return not tools
    if provider.get("status") != "available" or provider.get("supports_provider_read") is not True:
        return False
    from .mcp_catalog import compose_catalog, ToolCatalogError
    from .mcp_tool_scope import required_scope
    try:
        compose_catalog(tools)
        return all(abb_provider_scope_allowed(provider["provider"], t["name"],
                   required_scope(t), owner_bound=grant[1]) for t in tools)
    except (ToolCatalogError, TypeError, ValueError):
        return False


ABB_DEPLOYMENT_APPLICATIONS = frozenset({"arthexis", "ocpp_reports"})
ABB_DEPLOYMENT_OPERATIONS = frozenset({"deployment_discovery", "deployment_preview",
                                       "deployment_status", "deployment_run"})


def validate_abb_deployment_application(application):
    if type(application) is not str or application not in ABB_DEPLOYMENT_APPLICATIONS:
        raise PermissionError("deployment_permission_denied")


def validate_abb_relay_request(request):
    op = request["operation"]
    if op in ABB_DEPLOYMENT_OPERATIONS:
        if op != "deployment_discovery":
            validate_abb_deployment_application(request.get("application"))
        return
    if op in RELAY_ONLY_OPERATIONS or op == "provider_list":
        return
    if (op == "provider_read" and abb_provider_scope_allowed(
            request.get("provider"), request.get("tool"), "read", owner_bound=False)
            and type(request.get("arguments")) is dict):
        return
    if (op in ("provider_owner_read", "provider_owner_execute")
            and abb_provider_scope_allowed(request.get("provider"), request.get("tool"),
                                  op.removeprefix("provider_owner_"), owner_bound=True)
            and type(request.get("arguments")) is dict):
        return
    raise PermissionError("relay-only node operation denied")


def abb_ocpp_registration(registration):
    """Only the root-owned, immutable CSMS v1 read manifest opts ABB in."""
    if registration.source_id != "ocpp" or not registration.enabled:
        return False
    executable = ("/home/ubuntu/.local/share/ocpp-csms/releases/"
                  + registration.revision[:12] + "/venv/bin/ocpp-csms-mcp")
    return (registration.executable == executable
            and registration.argv == (executable, "--data-dir",
                                     "/home/ubuntu/ocpp-csms-data/schemas/8")
            and registration.deployment is None)


def abb_ocpp_catalog_allowed(provider):
    return (type(provider) is dict and provider.get("provider") == "ocpp"
            and abb_provider_catalog_allowed(provider))


_NODE = re.compile(r"(?:gway-[0-9]{3,}|ocpp-abb-1)\Z")
_REQUEST = re.compile(r"[a-f0-9]{32}$")


def command_digest(node: str, command: str, identity: str) -> str:
    """Unambiguous digest of request data, not a grant of permission."""
    import hashlib
    encoded = json.dumps([SCHEMA_VERSION, node, command, identity],
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_command(node, command):
    if type(node) is not str or not _NODE.fullmatch(node):
        raise ValueError("invalid node")
    if type(command) is not str or not command.strip() or "\x00" in command:
        raise ValueError("invalid shell command")
    if len(command.encode("utf-8")) > MAX_COMMAND_BYTES:
        raise ValueError("shell command exceeds size bound")
    return command


def preview(node, command, inventory, *, effective_concurrency=1):
    """Check an already authenticated Watchtower view; never resolve a client IP."""
    validate_command(node, command)
    if type(inventory) is not dict or type(inventory.get("nodes")) is not list:
        raise ValueError("node inventory unavailable")
    matches = [row for row in inventory["nodes"]
               if type(row) is dict and row.get("node") == node]
    if len(matches) != 1:
        raise ValueError("node is not enrolled")
    row = matches[0]
    if (row.get("registered") is not True or row.get("identity_verified") is not True
            or type(row.get("execute_available")) is not bool):
        raise ValueError("node identity or execution gate unavailable")
    if effective_concurrency is not None and (type(effective_concurrency) is not int
            or not 1 <= effective_concurrency <= 8):
        raise ValueError("invalid reported executor concurrency")
    # A preview is information, not a dispatch permit.
    # Its nonce must never be used as an execution request ID.
    import secrets
    now = datetime.now(timezone.utc)
    return {
        "schema": SCHEMA_VERSION,
        "node": node,
        "shell": "/bin/sh",
        "command": command,
        "command_sha256": command_digest(node, command, row["node"]),
        "preview_id": secrets.token_hex(16),
        "expires_at": (now + timedelta(seconds=PREVIEW_TTL_SECONDS)).isoformat(),
        "limits": {**DEFAULT_LIMITS, "concurrent_jobs_per_node": effective_concurrency},
        "authorization": {"required_scope": "gway:execute",
                          "approval_required": False},
        "status": "preview_only",
        "execute_available": row["execute_available"],
        "execution_health": "unverified",
    }


def validate_transition(previous, next_state):
    if previous not in STATES or next_state not in STATES:
        raise ValueError("invalid job state")
    if next_state not in TRANSITIONS.get(previous, frozenset()):
        raise ValueError("invalid job state transition")
    return next_state


def validate_result(result):
    """Validate a versioned job result shape; does not persist or execute jobs."""
    if type(result) is not dict or result.get("schema") != SCHEMA_VERSION:
        raise ValueError("invalid job result")
    if type(result.get("request_id")) is not str or not _REQUEST.fullmatch(result["request_id"]):
        raise ValueError("invalid request ID")
    if type(result.get("node")) is not str or not _NODE.fullmatch(result["node"]):
        raise ValueError("invalid result node")
    if result.get("status") not in STATES:
        raise ValueError("invalid result status")
    if type(result.get("stdout")) is not str or type(result.get("stderr")) is not str:
        raise ValueError("invalid result output")
    if len(result["stdout"].encode("utf-8")) + len(result["stderr"].encode("utf-8")) > MAX_OUTPUT_CHUNK:
        raise ValueError("output chunk exceeds bound")
    if type(result.get("truncated")) is not bool:
        raise ValueError("missing truncation marker")
    if type(result.get("cursor")) not in (str, type(None)):
        raise ValueError("invalid output cursor")
    if result.get("exit_code") is not None and type(result["exit_code"]) is not int:
        raise ValueError("invalid exit code")
    if result["status"] not in TERMINAL and result["exit_code"] is not None:
        raise ValueError("running job cannot have exit code")
    for key in ("started_at", "finished_at"):
        stamp = result.get(key)
        if stamp is not None:
            try:
                dt = datetime.fromisoformat(stamp)
                if dt.tzinfo is None:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError("invalid result timestamp") from None
    return result


def validate_request_id(request_id):
    if (type(request_id) is not str or len(request_id) != 32
            or any(c not in "0123456789abcdef" for c in request_id)):
        raise ValueError("invalid request ID")
    return request_id
