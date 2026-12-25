"""Loopback-only bearer gate for the read-only GWA MCP upstream.

Public Nginx activation and authenticated private transport are separate gates.
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler
from .mcp_bearer import BearerVerifier
from . import mcp_catalog_diagnostics as catalog_diagnostics
from . import snapshot_doctor
from .mcp_tool_scope import required_scope
from .activity_feed_mcp import FEED_TOOLS, FEED_NAMES, call_feed
from .artifact_mcp import ARTIFACT_TOOLS, ARTIFACT_NAMES, EXEC_NAMES as ARTIFACT_EXEC_NAMES, INTERNAL_SOURCE, call_artifact

MAX_BODY = 65536
MAX_RESPONSE = 262144
# Agent Ops read adapters may take 20 seconds; allow bounded bridge overhead.
UPSTREAM_TIMEOUT = 30
# Discovery must recover promptly when the legacy gway-001 backend is offline.
DISCOVERY_TIMEOUT = 3
FAILURE_CODES = frozenset({"upstream_unavailable", "federation_unavailable", "bridge_unavailable", "gateway_internal_error"})
ALLOWED_METHODS = frozenset({"server/discover", "initialize", "notifications/initialized", "tools/list", "tools/call"})
ALLOWED_TOOLS = frozenset({"mcp_source_status",
    "node_list", "node_capabilities", "node_file_download", "node_exec_preview",
    "node_exec", "node_result", "node_cancel", "node_deploy", "node_deploy_status",
    "node_deploy_preview", "node_deploy_discovery", "workspace_inspect", "mcp_catalog_inspect", "node_exec_diagnostic", "node_metadata_set", "node_inspect"})

EXEC_TOOL_NAMES = frozenset({"node_exec", "node_result", "node_cancel", "node_deploy", "node_deploy_status", "node_exec_diagnostic", "node_metadata_set", "node_inspect"})
from .watchtower_exec_failure_receipts import FailureReceipts, ExecutionStageError, REQUEST_ID
EXEC_SECURITY = {"securitySchemes": [{"type": "oauth2", "scopes": ["gway:execute"]}]}
READ_SECURITY = {"securitySchemes": [{"type": "oauth2", "scopes": ["gway:read"]}]}

from .node_metadata_mcp import METADATA_TOOL, call_owner_metadata

from .mcp_node_inspect import MAX_NODES, SECTIONS, inspect_nodes


def _visible_guidance(result):
    """Mirror only fixed public guidance. Keep the original receipt at index zero."""
    for key in ("gway/reconciliation", "gway/recovery"):
        meta = result.get("_meta", {})
        if key in meta:
            result["content"].append({"type": "text", "text": json.dumps(
                {key: meta[key]}, separators=(",", ":"))})


EXEC_TOOLS = (
    {"name": "node_inspect", "_meta": EXEC_SECURITY,
     "description": "Run bounded diagnostics on up to three eligible nodes. Select sections or omit for all. Pending requests can be read with node_result.",
     "inputSchema": {"type": "object", "properties": {
         "doctor": snapshot_doctor.OPTION,
         "nodes": {"type": "array", "minItems": 1, "maxItems": MAX_NODES,
                   "uniqueItems": True, "items": {"type": "string"}},
         "sections": {"type": "array", "minItems": 1, "maxItems": len(SECTIONS),
                      "uniqueItems": True, "items": {"type": "string", "enum": list(SECTIONS)}}},
         "required": ["nodes"], "additionalProperties": False}},
    METADATA_TOOL,
    {"name": "node_exec_diagnostic", "_meta": EXEC_SECURITY,
     "description": "Read owned ledger state and bounded failure evidence; never executes.",
     "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {
         "request_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
         "required": ["request_id"], "additionalProperties": False}},
    {"name": "node_deploy", "_meta": EXEC_SECURITY,
     "description": "Start an allowlisted Ansible deployment on an attested node using a fixed root-owned service. Follow with node_deploy_status using the same request_id. No arbitrary shell, path, or options.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "application": {"type": "string"},
         "revision": {"type": "string", "enum": ["main"]},
         "request_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
         "required": ["node", "application", "request_id"], "additionalProperties": False}},
    {"name": "node_deploy_status", "_meta": EXEC_SECURITY,
     "description": "Read the same deployment request_id. Inspect progress.outcome for verified revision and health. Never resubmit an uncertain start.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "application": {"type": "string"},
         "revision": {"type": "string", "enum": ["main"]},
         "request_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
         "required": ["node", "application", "request_id"], "additionalProperties": False}},
    {"name":"node_exec", "_meta": EXEC_SECURITY, "description":"Run a command on an eligible node; return short job results inline, or a request_id for longer jobs.",
     "inputSchema":{"type":"object","properties":{
         "node":{"type":"string"},"command":{"type":"string","maxLength":4096},
         "request_id":{"type":"string","pattern":"^[0-9a-f]{32}$"},
         "wait_seconds":{"type":"integer","minimum":0,"maximum":10,"description":"Use 0 for a handle immediately after dispatch. Inline polling stops early when the response budget is low."},
         "profile":{"type":"string","enum":["standard","extended","auto"],
                    "description":"Asynchronous. Auto requires both minima and selects the smallest allowed profile. Omit for ordinary execution."},
         "min_runtime_seconds":{"type":"integer","minimum":1,"maximum":900,"description":"Auto only."},
         "min_memory_mib":{"type":"integer","minimum":1,"maximum":1024,"description":"Auto only."}},
         "required":["node","command","request_id"],"additionalProperties":False}},
    {"name":"node_result", "_meta": EXEC_SECURITY, "description":"Read output using the original request_id. For active jobs, pass progress.resume_cursor as the next integer byte offset. For completed pages, use cursor until null.",
     "inputSchema":{"type":"object","properties":{
         "request_id":{"type":"string"},"cursor":{"type":"integer","minimum":0}},
         "required":["request_id"],"additionalProperties":False}},
    {"name":"node_cancel", "_meta": EXEC_SECURITY, "description":"Cancel the requester's remote job.",
     "inputSchema":{"type":"object","properties":{"request_id":{"type":"string"}},
         "required":["request_id"],"additionalProperties":False}},
)

NODE_TOOLS = (
    {"name": "node_deploy_discovery", "_meta": READ_SECURITY,
     "description": "Inspect live node-owned deployment declarations; no execution or paths.",
     "inputSchema": {"type": "object", "properties": {"node": {"type": "string"}},
                     "required": ["node"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "node_file_download", "_meta": READ_SECURITY,
     "description": "Read one 8 KiB Base64 chunk of a file up to 1 MiB from the operator-provisioned node export directory. Reassemble chunks using next_offset and verify sha256.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "filename": {"type": "string", "minLength": 1, "maxLength": 255},
         "offset": {"type": "integer", "minimum": 0, "maximum": 1048576}},
         "required": ["node", "filename", "offset"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "mcp_catalog_inspect", "_meta": READ_SECURITY,
     "description": "Inspect the live Watchtower federated MCP catalog, origin and required OAuth scope; optionally compare client names and fingerprint schemas.",
     "inputSchema": catalog_diagnostics.INSPECT_INPUT,
     "annotations": {"readOnlyHint": True}},
    {"name": "workspace_inspect", "_meta": READ_SECURITY,
     "description": "Inspect an allowlisted repository on the authenticated node; unknown evidence is explicit.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"}, "repository": {"type": "string"}},
         "required": ["node", "repository"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "node_deploy_preview", "_meta": READ_SECURITY,
     "description": "Check a fixed Ansible deployment recipe and current node eligibility without executing.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "application": {"type": "string"},
         "revision": {"type": "string", "enum": ["main"]}},
         "required": ["node", "application"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "node_list", "_meta": READ_SECURITY, "description": "List active enrolled nodes and owner-declared operational metadata (read-only; unclassified is not a lab assignment).",
     "inputSchema": {"type": "object", "properties": {"doctor": snapshot_doctor.OPTION}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "node_capabilities", "_meta": READ_SECURITY, "description": "Inspect registration capability and owner-declared operational metadata for one enrolled node; no command execution.",
     "inputSchema": {"type": "object", "properties": {"doctor": snapshot_doctor.OPTION, "node": {"type": "string"}},
                     "required": ["node"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "node_exec_preview", "_meta": READ_SECURITY, "description": "Preview a shell command for an attested node; never executes.",
     "inputSchema": {"type": "object",
                     "properties": {"node": {"type": "string"}, "command": {"type": "string", "maxLength": 4096}},
                     "required": ["node", "command"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
)

AUTH_CHALLENGE = (
    'Bearer resource_metadata="https://remote.arthexis.com/.well-known/oauth-protected-resource/mcp", '
    'scope="gway:execute", error="insufficient_scope", '
    'error_description="Execution requires gway:execute authorization"'
)


def admitted_federated_scope(federation, name, arguments, routes, *, has_read, has_exec):
    # Combined credentials have already been verified for read. Select that
    # authority only for the opt-in exact lookup on the authenticated snapshot.
    if has_read and has_exec and name == "agentops__task_status":
        eligible = getattr(type(federation), "exact_task_status_read", None)
        if callable(eligible) and eligible(federation, name, arguments, routes):
            return "read"
    return "execute" if has_exec else "read"


def scoped_tool(tool, scheme):
    """Mirror the standard securitySchemes top-level and in _meta for compatibility."""
    security = scheme["securitySchemes"]
    return {**tool, "securitySchemes": security,
            "_meta": {**tool.get("_meta", {}), "securitySchemes": security}}


def local_node_result(method, arguments, *, execution=None):
    """Only inventory operations, never a shell or user-supplied address."""
    from . import node_registry_inventory
    if method == "node_deploy_discovery" and type(arguments) is dict and set(arguments) == {"node"}:
        if execution is None:
            raise PermissionError("deployment unavailable")
        return execution.deployment_discovery(**arguments)
    if method == "node_deploy_preview" and type(arguments) is dict and \
            {"node", "application"} <= set(arguments) and \
            set(arguments) <= {"node", "application", "revision"}:
        if execution is None:
            raise PermissionError("deployment unavailable")
        return execution.deployment_preview(**arguments)
    if method == "node_list" and arguments == {}:
        from .execution_health import project_health
        from .mcp_monitor_projection import add_monitor_status
        return add_monitor_status(project_health(node_registry_inventory.public_nodes(execution_enabled=execution is not None), execution))
    if method == "node_capabilities" and type(arguments) is dict and set(arguments) == {"node"}:
        from .execution_health import project_health
        return project_health(node_registry_inventory.capabilities(arguments["node"], execution_enabled=execution is not None), execution)
    if method == "node_exec_preview" and type(arguments) is dict and set(arguments) == {"node", "command"}:
        from .node_exec_contract import preview
        inventory = node_registry_inventory.public_nodes(execution_enabled=execution is not None)
        # Only query the already-pinned, operator-enabled node; never accept an
        # address or host selector from the MCP request.
        concurrency = None
        if execution is not None and (arguments["node"] in execution.relay.transport.transports if hasattr(execution.relay.transport, "transports") else arguments["node"] == execution.relay.transport.node.node):
            try:
                import secrets
                observed = execution.relay.transport.invoke({
                    "operation": "limits", "node": arguments["node"],
                    "request_id": secrets.token_hex(16)})
                value = observed.get("concurrent_jobs_per_node")
                if type(value) is int and 1 <= value <= 8:
                    concurrency = value
            except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.SubprocessError):
                pass  # Unavailable is not the same as the legacy static value.
        return preview(arguments["node"], arguments["command"], inventory,
                       effective_concurrency=concurrency)
    raise ValueError("invalid node inventory arguments")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def payload_is_exec(raw):
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return False
    return (type(payload) is dict and payload.get("method") == "tools/call"
            and type(payload.get("params")) is dict
            and payload["params"].get("name") in EXEC_TOOL_NAMES)

SOURCE_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{1,39}__[a-z][a-z0-9_]{0,63}$")


def _discover_catalog(federation, **kwargs):
    # Separately scoped to read-only catalog views; dispatch uses strict discovery.
    return getattr(federation, "discover_catalog", federation.discover)(**kwargs)


def federated_source_status(federation, *, artifact_api=None):
    """Summarize the exact node-federated routes, without exposing transport details."""
    declarations, routes = _discover_catalog(federation)
    schemas = {tool["name"]: tool.get("inputSchema") for tool in declarations}
    revisions = getattr(routes, "registration_revisions", {})
    sources = {}
    contracts = {}
    aliases = 0
    for name in sorted(routes):
        route = routes[name]
        if len(route) > 6 and route[6] == "alias":
            aliases += 1
            continue
        candidates = route[5].values() if len(route) > 5 else (route,)
        for candidate in candidates:
            node, source, operation, scope = candidate[:4]
            if source == INTERNAL_SOURCE or (artifact_api is not None and source == "desktop" and operation == "capture"):
                continue
            item = sources.setdefault((node, source), {
                "source": source, "node": node, "enabled": True,
                "status": "available", "tools": [],
                "withheld_execute_count": 0})
            contracts.setdefault((node, source), {})[name] = [scope, schemas.get(name)]
            if scope == "read":
                item["tools"].append(name)
            else:
                item["withheld_execute_count"] += 1
    for key, item in sources.items():
        item["registration_revision"] = revisions.get(key)
        item["contract_sha256"] = catalog_diagnostics.contract_fingerprint(contracts[key])
    result = {"sources": list(sources.values()), "legacy_alias_count": aliases,
              "registered_count": len(sources), "discovery": "node_federation"}
    if hasattr(routes, "health"):
        result["node_discovery"] = routes.health
        conflicts = getattr(routes, "withheld_conflicts", 0)
        result["withheld_contract_count"] = conflicts
        result["partial"] = bool(conflicts) or any(
            h["state"] not in ("available", "excluded")
            or (h["state"] == "available" and h.get("provider_count") !=
                h.get("declared_provider_count", h.get("provider_count")))
            for h in routes.health.values())
    return result


def _project_catalog(catalog, routes):
    """One classification/projection for actual tools/list and inspect output."""
    rows = []
    for tool in catalog:
        name = tool["name"]
        route = routes.get(name)
        # Watchtower-local execute tools keep their fixed OAuth requirement,
        # including the read-like diagnostic. Dynamic providers are classified
        # using the *authenticated* route, never a caller-provided scope.
        scope = route[3] if route else ("execute" if name in EXEC_TOOL_NAMES or name == "feed__publish" else
                required_scope(tool) if trusted_source_tool(tool) else "read")
        row = {"name": name, "origin": "federated" if route else "builtin",
                     "node": route[0] if route else None,
                     "source": route[1] if route else None,
                     "classification": scope,
                     "required_scope": "gway:execute" if scope == "execute" else "gway:read"}
        if route and len(route) > 5:
            row["nodes"] = sorted(route[5])
            row["node"] = row["nodes"][0] if len(row["nodes"]) == 1 else None
            row["legacy_alias"] = len(route) > 6 and route[6] == "alias"
        rows.append(row)
    return {"schema": 1, "discovery": "node_federation", "tools": rows,
            "count": len(rows)}


def inspect_federated_catalog(federation, *, builtins=()):
    """Backward-compatible pure projection of an independently discovered catalog."""
    return _project_catalog(*_discover_catalog(federation, builtins=builtins))


def effective_catalog(upstream_tools, *, federation=None, execution=None, activity_feed=None, artifact_api=None):
    """Construct the *same* effective list for tools/list and mcp_catalog_inspect.

    No additional tool registrations, approvals, transports or lookups. The
    node's authenticated federation owns each dynamic tool and its scope.
    """
    if type(upstream_tools) is not list:
        raise ValueError("invalid backend catalog")
    local_names = {tool["name"] for tool in NODE_TOOLS + EXEC_TOOLS} | FEED_NAMES
    if artifact_api is not None:
        local_names |= ARTIFACT_NAMES
    if any(type(tool) is not dict or type(tool.get("name")) is not str
           or tool["name"] in local_names for tool in upstream_tools):
        raise ValueError("invalid or shadowed backend tool")
    names = [tool["name"] for tool in upstream_tools]
    if len(names) != len(set(names)):
        raise ValueError("duplicate backend tools")
    private_tools = [tool for tool in upstream_tools if tool["name"] in ALLOWED_TOOLS]
    if federation is not None:
        selected, routes = _discover_catalog(
            federation, builtins=private_tools + list(NODE_TOOLS) + list(EXEC_TOOLS) + list(FEED_TOOLS))
        # These local declarations are appended in their original order below.
        routes = {name: route for name, route in routes.items()
                  if route[1] != INTERNAL_SOURCE and not (artifact_api is not None and route[1] == 'desktop' and route[2] == 'capture')}
        tools = [tool for tool in selected if tool["name"] not in local_names
                 and (tool["name"] in routes or tool in private_tools)]
    else:
        tools, routes = private_tools, {}
    tools = tools + list(NODE_TOOLS) + (list(EXEC_TOOLS) if execution is not None else [])
    if activity_feed is not None:
        tools += list(FEED_TOOLS)
    if artifact_api is not None:
        tools += list(ARTIFACT_TOOLS)
    projection = _project_catalog(tools, routes)
    scoped = [scoped_tool(tool, EXEC_SECURITY if row["required_scope"] == "gway:execute"
                          else READ_SECURITY)
              for tool, row in zip(tools, projection["tools"])]
    return scoped, projection


def trusted_source_tool(tool):
    """Backend admits the provider; annotations declare the tool scope."""
    return (type(tool) is dict and type(tool.get('name')) is str
            and SOURCE_TOOL_NAME.fullmatch(tool['name']) is not None
            and type(tool.get('inputSchema')) is dict)


def inspect_rpc(raw, approved_sources=()):
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        return False
    if type(data) is not dict or data.get("jsonrpc") != "2.0":
        return False
    method = data.get("method")
    if method not in ALLOWED_METHODS:
        return False
    if method == "tools/call":
        params = data.get("params")
        return type(params) is dict and (params.get("name") in ALLOWED_TOOLS or
                (type(params.get("name")) is str and SOURCE_TOOL_NAME.fullmatch(params["name"]) is not None))
    return True

def _log_directed_routing_timing(discovery_ms, forwarding_ms, outcome, *, android_path=None):
    """Record phase timings only; Android details use bounded operation classes."""
    row = {"discovery_ms": discovery_ms, "forwarding_ms": forwarding_ms, "outcome": outcome}
    if android_path is not None:
        row["android_path"] = android_path
    print("gway_mcp_directed_timing " + json.dumps(row, separators=(",", ":")),
          file=sys.stderr, flush=True)


# Diagnostic vocabulary is fixed; never emit exception text, caller values,
# headers or unverified provider names. Keep existing HTTP denial semantics.
_FEDERATION_REJECTION_DETAILS = frozenset({
    "invalid_node_catalogs", "invalid_node_catalog", "too_many_providers",
    "invalid_provider", "invalid_provider_capability", "invalid_tools",
    "ambiguous_provider", "invalid_public_provider", "invalid_tool",
    "invalid_tool_schema", "invalid_provider_call", "unknown_node",
    "node_required", "node_route_unavailable", "alias_node_mismatch",
    "reserved_routing_argument", "incompatible_tool_scope",
    "incompatible_tool_contract", "ambiguous_public_alias",
    "provider_read_receiver_unsupported", "unexpected_selected_provider",
    "principal_bound_transport_unavailable", "unexpected_provider_principal",
    "invalid_direct_read",
})
_FEDERATION_REJECTION_STAGES = frozenset({
    "discovery", "admission", "forwarding", "response",
})
_FEDERATION_REJECTION_OPERATIONS = frozenset({
    "ocpp__charger_list", "gway_002_ocpp__charger_list", "gway_005_ocpp__charger_list",
})


def _federated_rejection_context(stage, name, exc=None, *, detail=None,
                                 route=None, arguments=None, enrolled_nodes=None):
    from .mcp_federated_catalog import FederationError
    # Only exact, reviewed exception codes survive. Other exceptions get a
    # fixed classification, including subclasses with arbitrary messages.
    if detail not in ("invalid_node_argument", "resolver_unavailable", "ssh_exit", "runtime_error",
                      "provider_timeout", "provider_unavailable", "ssh_reply_exit"):
        if isinstance(exc, FederationError):
            candidate = exc.args[0] if len(exc.args) == 1 else None
            detail = (candidate if type(candidate) is str
                      and candidate in _FEDERATION_REJECTION_DETAILS else "federation_error")
        else:
            detail = ("type_error" if isinstance(exc, TypeError) else
                      "key_error" if isinstance(exc, KeyError) else "value_error")
    context = {
        "stage": stage if stage in _FEDERATION_REJECTION_STAGES else "unknown",
        "detail": detail,
        "operation": name if name in _FEDERATION_REJECTION_OPERATIONS else "other",
    }
    from .mcp_provider_delivery import NodeReplyTooLarge
    if type(exc) is NodeReplyTooLarge:
        context.update(detail="node_reply_too_large", reply_bytes=exc.size,
                       limit_bytes=exc.limit)
    elif type(exc) is ValueError and exc.args == ("invalid_provider_image",):
        context["detail"] = "invalid_provider_image"
    # A catalog entry authenticates the tool name; syntax alone does not.
    if route is not None:
        context["tool"] = name
    if type(arguments) is not dict:
        return context
    if "node" not in arguments:
        # Report a pinned route but never guess a target for a canonical call.
        if route is not None and (len(route) < 6 or (len(route) > 6 and route[6] == "alias")):
            context["target_node"] = route[0]
        return context
    node = arguments["node"]
    if type(node) is not str or not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", node):
        return context
    registered = route is not None and (node in route[5] if len(route) > 5 else node == route[0])
    if not registered and callable(enrolled_nodes):
        try:
            registered = node in enrolled_nodes()
        except Exception:
            # Best-effort diagnostics must not change the denial.
            pass
    if registered:
        context["target_node"] = node
    return context


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _audit_rejection(self, status, reason, *, federation_context=None):
        # Never trust inbound correlation IDs or record raw request values.
        allowed = frozenset(("origin_header","lcd_event_rejected","rpc_policy","feed_unavailable","execution_unavailable_or_invalid","legacy_tool_unregistered","federation_disabled","federated_route_missing","federated_call_rejected","insufficient_scope","authentication_required","federated_permission_denied","federated_transport_failure","federated_invalid_request","unspecified"))
        if reason not in allowed:
            reason = "unspecified"
        route = "mcp" if self.path == "/mcp" else (
            "lcd_event" if self.path == "/v1/lcd-sound/event" else "other")
        request_id = secrets.token_hex(16)
        record = {
            "request_id": request_id, "http_status": status,
            "route": route, "origin": "watchtower_gateway",
            "reason_code": reason,
        }
        if reason in {"federated_invalid_request", "federated_transport_failure"} and federation_context is not None:
            record["federation"] = federation_context
        print("gway_mcp_rejection " + json.dumps(record, separators=(",", ":")),
              file=sys.stderr, flush=True)
        return request_id

    def _audit_execution(self, name, arguments, phase, selected=None):
        # Only authenticated requests; fixed vocabulary, never raw payload or identity.
        if name not in {"node_exec", "node_result"} or type(arguments) is not dict:
            return
        rid = arguments.get("request_id")
        if type(rid) is not str or not REQUEST_ID.fullmatch(rid):
            return
        record = {"execution_request_id": rid, "operation": name, "phase": phase}
        if type(selected) is dict and selected.get("request_id") == rid:
            state = selected.get("status")
            from .watchtower_exec_transport import ALL_STATES
            if type(state) is str and state in ALL_STATES:
                record["reported_state"] = state
        try:
            print("gway_exec_observation " + json.dumps(record, separators=(",", ":")),
                  file=sys.stderr, flush=True)
        except OSError:
            pass

    def reject_catalog(self, stage, exc=None, *, upstream_status=None):
        """Correlate catalog failures without logging raw data or changing the response."""
        from .mcp_catalog import ToolCatalogError
        from .mcp_federated_catalog import FederationError
        from .mcp_node_routing import ToolContractConflict

        stages = {"source_discovery", "backend_request", "backend_status",
                  "backend_size", "backend_decode", "catalog_compose", "catalog_size"}
        detail = "unspecified"
        if isinstance(exc, FederationError):
            reason = exc.args[0] if len(exc.args) == 1 else None
            detail = reason if type(reason) is str and reason in _FEDERATION_REJECTION_DETAILS else "federation_error"
        elif isinstance(exc, ToolCatalogError):
            reason = exc.args[0] if len(exc.args) == 1 else None
            detail = ("duplicate_tool_name" if type(reason) is str and reason == "duplicate tool name"
                      else "tool_catalog_error")
        elif isinstance(exc, (ValueError, KeyError, TypeError, OSError, RuntimeError)):
            detail = next(name for kind, name in (
                (json.JSONDecodeError, "json_decode_error"), (KeyError, "key_error"),
                (TypeError, "type_error"), (OSError, "transport_error"),
                (RuntimeError, "runtime_error"), (ValueError, "value_error"))
                if isinstance(exc, kind))
        record = {"stage": stage if stage in stages else "unknown", "detail": detail}
        if isinstance(exc, ToolContractConflict):
            # The composer supplies validated route identifiers, never schema
            # values. Bound the identifiers again at the logging boundary.
            if (re.fullmatch(r"[a-z][a-z0-9_]{1,39}__[a-z][a-z0-9_]{0,63}", exc.tool)
                    and all(re.fullmatch(r"[a-z][a-z0-9-]{1,63}", node) for node in exc.nodes)):
                record["tool"] = exc.tool
                record["nodes"] = sorted(exc.nodes)
                record["fields"] = list(exc.fields)
        if type(upstream_status) is int and 100 <= upstream_status <= 599:
            record["upstream_status"] = upstream_status
        return self.reject(502, catalog_diagnostic=record)

    def reject(self, status, *, scope=None, failure_code=None, reason=None,
               federation_context=None, catalog_diagnostic=None):
        # Do not reflect exception text, RPC arguments, bearer tokens or host
        # paths. A server-generated incident ID correlates the HTTP failure
        # with a private systemd journal entry.
        diagnostic = status in (502, 503)
        if diagnostic:
            code = failure_code if failure_code in FAILURE_CODES else "gateway_internal_error"
            incident_id = secrets.token_hex(12)
            body = json.dumps({"error": {"code": code, "incident_id": incident_id}},
                              separators=(",", ":")).encode("ascii")
            print(f"gway_mcp_failure code={code} incident_id={incident_id}",
                  file=sys.stderr, flush=True)
            if federation_context is not None:
                record = {"incident_id": incident_id, **federation_context}
                try:
                    print("gway_mcp_federation_failure " + json.dumps(record, separators=(",", ":")),
                          file=sys.stderr, flush=True)
                except OSError:
                    pass
            if catalog_diagnostic is not None:
                record = {"incident_id": incident_id, **catalog_diagnostic}
                try:
                    print("gway_mcp_catalog_failure " + json.dumps(record, separators=(",", ":")),
                          file=sys.stderr, flush=True)
                except OSError:
                    pass  # Supplemental diagnosis must not change the response.
        else:
            body = b""
        rejection_id = None
        if status in (401, 403):
            rejection_id = self._audit_rejection(
                status, reason or ("insufficient_scope" if scope == "gway:execute"
                                   else "authentication_required" if status == 401
                                   else "unspecified"), federation_context=federation_context)
        self.send_response(status)
        if rejection_id:
            self.send_header("X-Gway-Request-ID", rejection_id)
        if status == 401:
            # Default ChatGPT connection is an operator connection: request
            # execute from the first OAuth handshake. Execute credentials
            # already authorize read-only tools; no mid-session switching.
            # Explicit gway:read OAuth clients still work with read credentials.
            challenge = ('Bearer resource_metadata="https://remote.arthexis.com/.well-known/oauth-protected-resource/mcp", '
                         'scope="gway:execute"')
            if scope == "gway:execute":
                challenge += ', error="insufficient_scope"'
            self.send_header("WWW-Authenticate", challenge)
        if diagnostic:
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Gway-Failure-Code", code)
            self.send_header("X-Gway-Incident-ID", incident_id)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if diagnostic:
            self.wfile.write(body)

    def do_GET(self):
        from .operator_requests_http import is_request_path, handle as handle_request
        if is_request_path(self.path):
            return handle_request(self, "GET")
        from .mobile_feed_read import is_mobile_feed_path, handle_mobile_feed
        if is_mobile_feed_path(self.path):
            return handle_mobile_feed(self)
        if getattr(self.server, "activity_feed", None) is not None:
            from .activity_feed_http import is_feed_path, handle
            if is_feed_path(self.path):
                return handle(self, "GET")
        self.reject(405)

    def _lcd_sound_post(self):
        """Opt-in narrow event endpoint; disabled on all existing services."""
        if self.headers.get("Origin") is not None:
            return self.reject(403, reason="origin_header")
        if (self.headers.get("Transfer-Encoding") is not None
                or len(self.headers.get_all("Authorization", [])) != 1
                or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get("Content-Type", "").lower().strip() != "application/json"):
            return self.reject(400)
        supplied = self.headers.get("Authorization", "")
        if not supplied.startswith("Bearer "):
            return self.reject(401)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.reject(413)
        if not 0 < length <= 8192:
            return self.reject(413)
        raw = self.rfile.read(length)
        try:
            event = json.loads(raw)
            from .lcd_sound_ingress import forward_verified_bearer
            result = forward_verified_bearer(
                event, bearer=supplied[7:], verifier=self.server.registry,
                dispatch=self.server.lcd_sound_dispatch,
                load_grants=self.server.lcd_sound_grants_loader)
            if result["status"] == "uncertain":
                code = 202
            elif result["status"] == "failed":
                code = 502
            else:
                code = 200
            body = json.dumps(result, separators=(",", ":")).encode("utf-8")
            if len(body) > 8192:
                return self.reject(502)
        except (PermissionError, ValueError, TypeError, KeyError, OSError,
                RuntimeError, UnicodeError):
            return self.reject(403, reason="lcd_event_rejected")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        from .mobile_feed_push import PATH as PUSH_PATH, handle_registration
        if self.path.split("?", 1)[0] == PUSH_PATH:
            return handle_registration(self)
        from .operator_requests_http import is_request_path, handle as handle_request
        if is_request_path(self.path):
            return handle_request(self, "POST")
        if getattr(self.server, "activity_feed", None) is not None:
            from .activity_feed_http import is_feed_path, handle
            if is_feed_path(self.path):
                return handle(self, "POST")
        if (self.path == "/v1/lcd-sound/event"
                and getattr(self.server, "lcd_sound_ingress_enabled", False)):
            return self._lcd_sound_post()
        if self.path != "/mcp":
            return self.reject(404)
        if self.headers.get("Origin") is not None:
            return self.reject(403, reason="origin_header")
        if len(self.headers.get_all("Authorization", [])) != 1:
            return self.reject(401)
        supplied = self.headers.get("Authorization", "")
        if not supplied.startswith("Bearer "):
            return self.reject(401)
        token = supplied[7:]
        has_read = self.server.registry.verify(token)
        has_exec = self.server.registry.verify(token, required_scope="gway:execute")
        if not (has_read or has_exec):
            if (getattr(self.server,'health_probe_enabled',False) is True
                    and self.server.registry.verify(token,required_scope='gway:health-probe')):
                return self._process_authenticated(token,False,False,probe=True)
            return self.reject(401)
        # Node audiences are resolved after validating each tool call, not
        # fixed to gway-001 for the lifetime of an entire HTTP request.
        return self._process_authenticated(token, has_read, has_exec)

    def _bridge_node_tool(self, name, arguments, token):
        from .mcp_bridge_gateway_dispatch import dispatch_node_tool, OPERATIONS
        if self.server.bridge_sessions is None or self.server.bridge_transport is None:
            raise PermissionError("bridge session missing")
        operation, scope = OPERATIONS[name]
        if not self.server.registry.verify(token, required_scope=scope):
            raise PermissionError("insufficient bridge scope")
        if scope == "gway:execute":
            principal = self.server.registry.execution_principal(token)
        else:
            principal = self.server.bridge_sessions.read_principal(token)
        from .mcp_bridge_gateway_dispatch import resolve_bridge_audience
        from .mcp_bridge_gateway_session import gateway_bridge_session
        audience = resolve_bridge_audience(
            name, arguments, execution=self.server.execution, principal=principal)
        path, key = self.server.bridge_transport
        with gateway_bridge_session(
                self.server.bridge_sessions, bearer=token,
                audience=audience) as session_id:
            return dispatch_node_tool(
                socket_path=path, key=key, session_id=session_id,
                audience=audience, principal=principal, name=name,
                arguments=arguments)

    def _offline_backend(self, payload, version):
        """Serve only gateway-owned discovery; never cache backend-only tools."""
        method = payload["method"]
        params = payload.get("params", {})
        if method == "notifications/initialized":
            if "id" in payload or type(params) is not dict:
                return self.reject(400)
            self.send_response(202)
            self.send_header("MCP-Protocol-Version", version)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "initialize":
            requested = params.get("protocolVersion", "2025-03-26") if type(params) is dict else None
            if type(requested) is not str or not requested:
                return self.reject(400)
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "gway-agent-ops", "version": "0.1.0"}}
        elif method == "tools/list":
            allowed = {"_meta"} if version == "2026-07-28" else set()
            if type(params) is not dict or set(params) - allowed:
                return self.reject(400)
            try:
                tools, _ = effective_catalog(
                    [], federation=self.server.federation,
                    execution=self.server.execution, activity_feed=getattr(self.server, 'activity_feed', None),
                    artifact_api=getattr(self.server, 'artifact_api', None))
            except (OSError, ValueError, RuntimeError, PermissionError, TypeError, KeyError):
                return self.reject(502, failure_code="federation_unavailable")
            result = {"tools": tools}
        else:
            return self.reject(502)
        if version == "2026-07-28":
            result = {"resultType": "complete", **result}
        body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                           "result": result}, separators=(",", ":")).encode()
        if len(body) > MAX_RESPONSE:
            return self.reject(502)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("MCP-Protocol-Version", version)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _process_authenticated(self, token, has_read, has_exec, *, probe=False):
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return self.reject(415)
        if (self.headers.get("Transfer-Encoding") is not None
                or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("Content-Type", [])) != 1):
            return self.reject(400)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reject(413)
        if not 0 < length <= MAX_BODY:
            return self.reject(413)
        raw = self.rfile.read(length)
        if probe:
            if self.headers.get('MCP-Protocol-Version','2025-03-26')!='2025-03-26':
                return self.reject(400)
            from .mcp_health_probe_ingress import rpc
            try:
                response=rpc(self.server,token,json.loads(raw))
            except (PermissionError,ValueError,RuntimeError,OSError,TypeError,KeyError):
                return self.reject(403)
            body=b'' if response is None else json.dumps(response,separators=(',',':')).encode()
            if len(body)>8192:
                return self.reject(502)
            self.send_response(202 if response is None else 200)
            if response is not None:
                self.send_header('Content-Type','application/json')
            self.send_header('MCP-Protocol-Version','2025-03-26')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            if body:self.wfile.write(body)
            return
        if not inspect_rpc(raw, self.server.approved_sources):
            return self.reject(403, reason="rpc_policy")
        # Only a valid read credential reaches here. Missing execute scope
        # triggers the MCP tool-level OAuth UI without dispatching anything.
        # Keep all transport and RPC validation before returning a challenge.

        # Forward protocol metadata only after parsing the RPC. Never pass
        # arbitrary client-controlled headers to the private backend.
        payload = json.loads(raw)
        version = self.headers.get("MCP-Protocol-Version", "2025-03-26")
        if version not in ("2025-03-26", "2026-07-28"):
            return self.reject(400)
        if version == "2026-07-28":
            meta = payload.get("params", {}).get("_meta") if type(payload.get("params")) is dict else None
            if not isinstance(meta, dict) or meta.get("io.modelcontextprotocol/protocolVersion") != version:
                return self.reject(400)
        if payload["method"] == "tools/call" and payload.get("params", {}).get("name") in ARTIFACT_NAMES:
            api = getattr(self.server, "artifact_api", None)
            name = payload["params"]["name"]
            if api is None and name != "desktop__capture":
                return self.reject(403, reason="artifact_unavailable")
            if api is not None:
                if name in ARTIFACT_EXEC_NAMES and not has_exec:
                    return self.reject(401, scope="gway:execute")
                if "id" not in payload or set(payload["params"]) - {"name", "arguments", "_meta"}:
                    return self.reject(400)
                result = call_artifact(api, name, payload["params"].get("arguments", {}), token,
                                       "execute" if has_exec else "read")
                if version == "2026-07-28":
                    result = {"resultType": "complete", **result}
                body = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result},
                                  separators=(",", ":")).encode()
                if len(body) > MAX_RESPONSE:
                    return self.reject(502)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("MCP-Protocol-Version", version)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if payload["method"] == "tools/call" and payload.get("params", {}).get("name") in FEED_NAMES:
            api = getattr(self.server, "activity_feed", None)
            if api is None:
                return self.reject(403, reason="feed_unavailable")
            name = payload["params"]["name"]
            if name == "feed__publish" and not has_exec:
                return self.reject(401, scope="gway:execute")
            if "id" not in payload or set(payload["params"]) - {"name", "arguments", "_meta"}:
                return self.reject(400)
            result = call_feed(api, name, payload["params"].get("arguments", {}), token)
            if version == "2026-07-28":
                result = {"resultType": "complete", **result}
            body = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result},
                              separators=(",", ":")).encode()
            if len(body) > MAX_RESPONSE:
                return self.reject(502)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("MCP-Protocol-Version", version)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        # Report the same node-owned federation used by tools/list, not the
        # legacy upstream source policy. This makes missing node transport
        # visible without revealing endpoints, credentials or manifests.
        if (payload["method"] == "tools/call" and
                payload.get("params", {}).get("name") == "mcp_source_status" and
                self.server.federation is not None):
            try:
                selected = federated_source_status(self.server.federation, artifact_api=getattr(self.server, "artifact_api", None))
                # Classification counts are not caller admission. Report only verified
                # capability booleans, without revealing the credential or principal.
                selected["caller_admission"] = {"read": has_read, "execute": has_exec}
                if has_exec and self.server.execution is not None:
                    from .reliability_report import owner_baseline
                    baseline = owner_baseline(self.server.registry, token, self.server.execution)
                    if baseline is not None:
                        selected["reliability_14d"] = baseline
                result = {"content": [{"type": "text",
                                      "text": json.dumps(selected, separators=(",", ":"))}]}
                if version == "2026-07-28":
                    result = {"resultType": "complete", **result}
                body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                                   "result": result}, separators=(",", ":")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("MCP-Protocol-Version", version)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except (ValueError, PermissionError, RuntimeError, OSError, TypeError, KeyError) as exc:
                return self.reject_catalog("source_discovery", exc)
        if (payload["method"] == "tools/call" and
                payload.get("params", {}).get("name") == "mcp_catalog_inspect"):
            stage = "backend_request"
            try:
                arguments = payload["params"].get("arguments", {})
                catalog_diagnostics.validate_inspection(arguments)
                if self.server.federation is None:
                    raise ValueError("invalid catalog request")
                # Read the same private backend list as tools/list, then reuse
                # the *same* trusted catalog composer and scope projection.
                probe = json.dumps({"jsonrpc": "2.0", "id": 0,
                                    "method": "tools/list", "params": {}}).encode()
                headers = {"Authorization": "Bearer " + self.server.backend_token,
                           "Content-Type": "application/json",
                           "Accept": "application/json, text/event-stream",
                           "MCP-Protocol-Version": "2025-03-26"}
                try:
                    with self.server.opener.open(Request(self.server.upstream, probe,
                                                         headers), timeout=DISCOVERY_TIMEOUT) as upstream:
                        backend_reply = upstream.read(MAX_RESPONSE + 1)
                except HTTPError as exc:
                    exc.close()
                    return self.reject_catalog("backend_status", upstream_status=exc.code)
                except (OSError, URLError):
                    # Backend unavailable: only node-owned and gateway-owned
                    # tools are eligible, never stale backend declarations.
                    backend_tools = []
                else:
                    if len(backend_reply) > MAX_RESPONSE:
                        return self.reject_catalog("backend_size")
                    try:
                        backend_tools = json.loads(backend_reply)["result"]["tools"]
                    except (ValueError, TypeError, KeyError) as exc:
                        return self.reject_catalog("backend_decode", exc)
                stage = "catalog_compose"
                public_tools, selected = effective_catalog(
                    backend_tools, federation=self.server.federation,
                    execution=self.server.execution, activity_feed=getattr(self.server, 'activity_feed', None),
                    artifact_api=getattr(self.server, 'artifact_api', None))
                selected.update(catalog_diagnostics.comparison(public_tools, arguments))
                result = {"content": [{"type": "text",
                                      "text": json.dumps(selected, separators=(",", ":"))}]}
                if version == "2026-07-28":
                    result = {"resultType": "complete", **result}
                body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                                   "result": result}, separators=(",", ":")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("MCP-Protocol-Version", version)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except (ValueError, RuntimeError, OSError, TypeError, KeyError, URLError, HTTPError) as exc:
                return self.reject_catalog(stage, exc)
        if payload["method"] == "tools/call" and payload.get("params", {}).get("name") in EXEC_TOOL_NAMES:
            params = payload.get("params", {})
            args = params.get("arguments", {})
            from .execution_health import guidance
            if not has_exec:
                denied = {
                    "content": [{"type": "text",
                                 "text": "Execution requires gway:execute authorization."}],
                    "isError": True,
                    "_meta": {"mcp/www_authenticate": [AUTH_CHALLENGE], "gway/recovery": guidance("auth_scope")}
                }
                _visible_guidance(denied)
                if version == "2026-07-28":
                    denied = {"resultType": "complete", **denied}
                body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                                   "result": denied}, separators=(",", ":")).encode()
                rejection_id = self._audit_rejection(200, "insufficient_scope")
                self.send_response(200)
                self.send_header("X-Gway-Request-ID", rejection_id)
                self.send_header("Content-Type", "application/json")
                self.send_header("MCP-Protocol-Version", version)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.server.execution is None or type(args) is not dict:
                return self.reject(403, reason="execution_unavailable_or_invalid")
            name = params["name"]
            principal = None
            failures = FailureReceipts(getattr(self.server.execution, "ledger", None))
            try:
                principal = self.server.registry.execution_principal(token)
                self._audit_execution(name, args, "received")
                if name == "node_inspect":
                    def execute_inspection(arguments):
                        if self.server.bridge_transport is not None:
                            return self._bridge_node_tool("node_exec", arguments, token)
                        return self.server.execution.exec(principal=principal, **arguments)

                    explain, inspection = snapshot_doctor.options(args)
                    selected = inspect_nodes(inspection, ledger=self.server.execution.ledger,
                                             principal=principal, execute=execute_inspection)
                    if explain:
                        selected = {**selected, "doctor": snapshot_doctor.diagnose(selected)}
                elif name == "node_exec_diagnostic":
                    if set(args) != {"request_id"}:
                        raise ValueError("invalid diagnostic arguments")
                    selected = failures.inspect(args["request_id"], principal)
                elif name == "node_metadata_set":
                    self.server.registry.owner_execution_principal(token)
                    selected = call_owner_metadata(token, args)
                elif self.server.bridge_transport is not None:
                    selected = self._bridge_node_tool(name, args, token)
                elif name == "node_exec" and {"node","command","request_id"}.issubset(args) and set(args).issubset({"node","command","request_id","wait_seconds","profile","min_runtime_seconds","min_memory_mib"}):
                    from .node_exec_contract import validate_profile_request
                    validate_profile_request(args)
                    selected = self.server.execution.exec(principal=principal, **args)
                elif name in ("node_deploy", "node_deploy_status") and {"node", "application", "request_id"} <= set(args) and set(args) <= {"node", "application", "request_id", "revision"}:
                    selected = self.server.execution.deployment(
                        principal=principal, status=name == "node_deploy_status", **args)
                elif name == "node_result" and set(args).issubset({"request_id","cursor"}) and "request_id" in args:
                    selected = self.server.execution.result(principal=principal, **args)
                elif name == "node_cancel" and set(args) == {"request_id"}:
                    selected = self.server.execution.cancel(principal=principal, **args)
                else:
                    raise ValueError("invalid tool arguments")
                reason = None
                if (name == "node_exec" and type(selected) is dict
                        and type(args) is dict
                        and selected.get("request_id") == args.get("request_id")
                        and selected.get("node") == args.get("node")
                        and selected.get("status") == "uncertain"
                        and selected.get("failure_stage") in (
                            "ssh_transport", "worker_readiness")):
                    reason = selected["failure_stage"]
                    failures.record(args["request_id"], principal,
                                          selected["failure_stage"], "failure")
                    selected = {key: value for key, value in selected.items()
                                if key != "failure_stage"}
                if name in {"node_exec", "node_result", "node_exec_diagnostic"} and type(selected) is dict:
                    from .node_exec_contract import PROFILE_ADMISSION_DETAILS, PROFILE_NEGOTIATION_STAGES
                    if selected.get("reason") in ("capacity_or_admission", "capacity_exhausted", "dispatch_deadline_exhausted"):
                        reason = selected["reason"]
                        detail = selected.get("admission_detail")
                        if reason == "capacity_or_admission" and type(detail) is str and detail in PROFILE_ADMISSION_DETAILS:
                            reason = detail
                    elif selected.get("status") == "blocked" and selected.get("attempt_dispatched") is False and selected.get("reason") in PROFILE_NEGOTIATION_STAGES:
                        reason = selected["reason"]
                    elif selected.get("status") in ("uncertain", "unknown") or (
                            name == "node_exec_diagnostic" and selected.get("status") in ("failure", "blocked")):
                        reason = reason or selected.get("stage") or "outcome_unknown"
                self._audit_execution(name, args, "returned", selected)
                result = {"content":[{"type":"text","text":json.dumps(selected,separators=(",",":"))}]}
                progress = None
                if name == "node_exec_diagnostic" and type(selected) is dict:
                    from .watchtower_exec_failure_receipts import reconciliation
                    progress = reconciliation(selected.get("ledger_state"))
                if progress:
                    result["_meta"] = {"gway/reconciliation": progress}
                elif reason:
                    recovery = guidance(reason)
                    if (type(selected) is dict and selected.get("reason") == "capacity_or_admission"
                            and selected.get("admission_detail") == reason):
                        # A correlated receiver refusal is conclusive for this dispatch,
                        # even when the detail is also used before negotiation.
                        recovery["dispatched"] = False
                    result["_meta"] = {"gway/recovery": recovery}
            except (PermissionError, ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
                if principal is not None:
                    self._audit_execution(name, args, "rejected")
                if name == "node_exec" and type(args) is dict:
                    # Only typed errors from the origin prove a failure stage.
                    # A bridge exception is opaque: never claim SSH/worker failure.
                    if isinstance(exc, ExecutionStageError):
                        failures.record(args.get("request_id"), principal,
                                              exc.stage, "failure")
                from .mcp_bridge_transport import BridgeReadUnavailable
                code = str(exc)
                if (name in {"node_deploy", "node_deploy_status"} and
                        code in BridgeReadUnavailable.CODES and code.startswith("deployment_")):
                    from .deployment_progress import progress
                    admission = (name == "node_deploy" and code in {
                        "deployment_capacity", "deployment_busy", "deployment_execution_disabled",
                        "deployment_inventory_binding_denied", "deployment_not_enabled",
                        "deployment_no_declaration", "deployment_declaration_invalid"})
                    evidence = {"state": "rejected", "phase": "preflight",
                                "mutated": False} if admission else {}
                    result = {"content": [{"type": "text", "text": json.dumps({
                        "error": "Deployment request rejected", "code": code,
                        "progress": progress(None, None, evidence, code=code)})}], "isError": True}
                else:
                    from .watchtower_exec_failure_receipts import ProfileNegotiationError
                    if name == "node_exec" and isinstance(exc, ProfileNegotiationError):
                        result = {"content":[{"type":"text","text":json.dumps(exc.receipt(args["node"], args["request_id"]),separators=(",",":"))}],"isError":True}
                    else:
                        result = {"content":[{"type":"text","text":"Execution request rejected"}],"isError":True}
                reason = exc.stage if isinstance(exc, ExecutionStageError) else (
                    "deployment_unavailable" if name in {"node_deploy", "node_deploy_status"} else "outcome_unknown")
                result["_meta"] = {"gway/recovery": guidance(reason)}
            _visible_guidance(result)
            if version == "2026-07-28":
                result = {"resultType":"complete", **result}
            body = json.dumps({"jsonrpc":"2.0","id":payload.get("id"),"result":result},
                              separators=(",",":")).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("MCP-Protocol-Version",version)
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if payload["method"] == "tools/call" and payload.get("params", {}).get("name") in {"node_list", "node_capabilities", "node_file_download", "node_exec_preview", "node_deploy_preview", "node_deploy_discovery", "workspace_inspect"}:
            # The enrollment ledger lives on Watchtower. Never pass these tools
            # to gway-001, and never grant the gateway access to the root DB.
            started = time.monotonic()
            arguments = payload["params"].get("arguments", {})
            try:
                explain = False
                if payload["params"]["name"] in {"node_list", "node_capabilities"}:
                    explain, arguments = snapshot_doctor.options(arguments)
                if self.server.bridge_transport is not None:
                    selected = self._bridge_node_tool(
                        payload["params"]["name"], arguments, token)
                elif payload["params"]["name"] == "workspace_inspect":
                    # Only the separate authenticated node read bridge may inspect.
                    # Never impersonate a node through Watchtower-local env/config.
                    raise PermissionError("attested read bridge unavailable")
                else:
                    # The installed Watchtower may use its existing authenticated
                    # local execution service instead of the optional signed bridge.
                    # Preserve only the same fixed deployment diagnostic codes.
                    try:
                        selected = local_node_result(payload["params"]["name"], arguments, execution=self.server.execution)
                    except (PermissionError, ValueError) as exc:
                        from .mcp_bridge_transport import BridgeReadUnavailable
                        if (payload["params"]["name"] in {"node_deploy_preview", "node_deploy_discovery"}
                                and str(exc) in BridgeReadUnavailable.CODES and str(exc).startswith("deployment_")):
                            raise BridgeReadUnavailable(str(exc)) from None
                        raise
                if (payload["params"]["name"] == "node_capabilities" and type(selected) is dict
                        and type(selected.get("readiness")) is dict):
                    selected["readiness"]["authorization"] = "execute_scope" if has_exec else "read_only"
                if explain:
                    selected = {**selected, "doctor": snapshot_doctor.diagnose(selected)}
                result = {"content": [{"type": "text", "text": json.dumps(selected, separators=(",", ":"))}]}
            except (OSError, ValueError, PermissionError, KeyError, TypeError, json.JSONDecodeError) as exc:
                from .execution_health import guidance
                # Do not return exception messages: they can contain paths or credentials.
                # WorkspaceUnavailable is a trusted local error with a fixed code.
                from .mcp_workspace_inspect import WorkspaceUnavailable
                from .mcp_bridge_transport import BridgeReadUnavailable
                code = (exc.code if isinstance(exc, (WorkspaceUnavailable, BridgeReadUnavailable))
                        else "deployment_preview_unavailable" if payload["params"]["name"] == "node_deploy_preview"
                        else "deployment_node_protocol_unavailable" if payload["params"]["name"] == "node_deploy_discovery"
                        else "workspace_inspection_unavailable" if payload["params"]["name"] == "workspace_inspect"
                        else "node_inventory_unavailable")
                result = {"content": [{"type": "text", "text": json.dumps({
                    "error": "Node inventory or deployment preview unavailable",
                    "code": code}, separators=(",", ":"))}], "isError": True}
                result["_meta"] = {"gway/recovery": guidance(
                    "deployment_unavailable" if code.startswith("deployment_") else "inventory_unavailable")}
            _visible_guidance(result)
            if payload["params"]["name"] in {"node_capabilities", "node_list"}:
                from .execution_health import observe_diagnostic
                observe_diagnostic(time.monotonic() - started)
            if version == "2026-07-28":
                result = {"resultType": "complete", **result}
            body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"), "result": result},
                              separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("MCP-Protocol-Version", version)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if version == "2026-07-28" and payload["method"] == "server/discover":
            result = {"resultType": "complete",
                      "supportedVersions": ["2026-07-28", "2025-03-26"],
                      "capabilities": {"tools": {}},
                      "_meta": {"io.modelcontextprotocol/serverInfo":
                                {"name": "gway-agent-ops", "version": "0.1.0"}}}
            body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                               "result": result}, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("MCP-Protocol-Version", version)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if (payload["method"] == "tools/call" and
                re.search(r"(?:^|_)desktop_artifact__", payload["params"]["name"])):
            return self.reject(403, reason="internal_artifact_route")
        # The field backend may still run legacy MCP. Adapt modern metadata
        # and complete results in this boundary without changing gway-001.
        adapt_modern = version == "2026-07-28"
        if adapt_modern:
            legacy_params = payload.get("params", {})
            if type(legacy_params) is dict:
                legacy_params = {k: v for k, v in legacy_params.items() if k != "_meta"}
            legacy_payload = {**payload, "params": legacy_params}
            raw = json.dumps(legacy_payload, separators=(",", ":")).encode("utf-8")
        # Validate source calls against the live trusted backend catalog. A
        # namespaced name alone is not authorization: unregistered tools fail closed.
        if (self.server.federation is None and payload["method"] == "tools/call"
                and SOURCE_TOOL_NAME.fullmatch(payload["params"]["name"])):
            probe = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list",
                                "params": {}}, separators=(",", ":")).encode()
            probe_headers = {"Authorization": "Bearer " + self.server.backend_token,
                             "Content-Type": "application/json",
                             "Accept": "application/json, text/event-stream",
                             "MCP-Protocol-Version": "2025-03-26"}
            try:
                with self.server.opener.open(Request(self.server.upstream, probe,
                        probe_headers, method="POST"), timeout=UPSTREAM_TIMEOUT) as response:
                    if response.status != 200:
                        return self.reject(502)
                    listed = json.loads(response.read(MAX_RESPONSE + 1))["result"]["tools"]
                matching = [tool for tool in listed if trusted_source_tool(tool)
                            and tool["name"] == payload["params"]["name"]]
                if len(matching) != 1:
                    return self.reject(403, reason="legacy_tool_unregistered")
                annotations = matching[0].get("annotations", {})
                is_read = (type(annotations) is dict and annotations.get("readOnlyHint") is True
                           and annotations.get("destructiveHint") is not True)
                if not is_read and not has_exec:
                    return self.reject(401, scope="gway:execute")
            except (OSError, URLError, HTTPError, ValueError, TypeError, KeyError):
                return self.reject(502)
        # Federated providers are resolved from attested nodes, not Watchtower policy.
        # The federation object is provisioned by the trusted service bootstrap.
        if payload["method"] == "tools/call" and SOURCE_TOOL_NAME.fullmatch(
                payload.get("params", {}).get("name", "")):
            if self.server.federation is None:
                return self.reject(403, reason="federation_disabled")
            route_diagnostic = os.environ.get("GWAY_MCP_ROUTE_TIMING") == "1" and isinstance(
                payload["params"].get("arguments"), dict) and "node" in payload["params"]["arguments"]
            from . import mcp_perf_profile as perf
            profile = perf.start(payload["params"]["name"], os.environ.get("GWAY_MCP_PERF_PROFILE") == "1")
            profile_outcome = "not_forwarded"
            measure = route_diagnostic or profile is not None
            discovery_ms = forwarding_ms = None
            phase_start = None
            phase = "discovery"
            rejection_stage = "discovery"
            outcome = "not_forwarded"
            android_path, timing_token = None, None
            rejection_route = None
            name = payload["params"]["name"]
            arguments = payload["params"].get("arguments", {})

            def invalid_rejection(exc=None, *, detail=None):
                return self.reject(403, reason="federated_invalid_request",
                    federation_context=_federated_rejection_context(
                        rejection_stage, name, exc, detail=detail,
                        route=rejection_route, arguments=arguments,
                        enrolled_nodes=getattr(self.server.federation, "nodes", None)))

            try:
                if type(arguments) is not dict:
                    return self.reject(400)
                if name.startswith("odoo__"):
                    from .watchtower_odoo_local import local_result
                    selected = local_result(name, arguments, os.environ)
                    if selected is not None:
                        perf.transport("local")
                        profile_outcome = (
                            "provider_error" if type(selected) is dict and selected.get("isError") is True else "ok")
                        from .mcp_gateway_federation import federated_tool_result
                        result = federated_tool_result(selected)
                        if version == "2026-07-28":
                            result = {"resultType": "complete", **result}
                        body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"), "result": result},
                                          separators=(",", ":")).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("MCP-Protocol-Version", version)
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if measure and name in ("android__status", "android__key"):
                    from . import android_path_timing as path_timing
                    tool = name.split("__", 1)[1]
                    tool_args = {key: value for key, value in arguments.items() if key != "node"}
                    if path_timing.targeted(arguments.get("node"), "android", tool, tool_args):
                        android_path, timing_token = path_timing.start()
                        android_path["kind"] = "status" if tool == "status" else "navigation"
                from .mcp_read_ssh_mux import read_request_scope
                with read_request_scope(arguments):
                    direct_provider = None
                    source = {"agentops__status": "agentops", "android__status": "android"}.get(name)
                    if source:
                        can_direct = getattr(type(self.server.federation), f"can_direct_{source}_status", None)
                        if callable(can_direct) and can_direct(self.server.federation, name, arguments):
                            direct_provider = source
                    if direct_provider is None:
                        bounded = getattr(type(self.server.federation), "bounded_read_provider", None)
                        if callable(bounded):
                            direct_provider = bounded(self.server.federation, name, arguments)
                    if direct_provider:
                        provider, scope, options = direct_provider, "read", {}
                        discovery_ms = 0 if measure else None
                    else:
                        resolver = getattr(type(self.server.federation), "discover_for_call", None)
                        if "node" in arguments:
                            node = arguments["node"]
                            if type(node) is not str or not callable(resolver):
                                return invalid_rejection(detail=(
                                    "invalid_node_argument" if type(node) is not str
                                    else "resolver_unavailable"))
                            if measure:
                                phase_start = time.monotonic_ns()
                            _, routes = self.server.federation.discover_for_call(name, node=node)
                            if measure:
                                discovery_ms = (time.monotonic_ns() - phase_start) // 1_000_000
                                phase_start = None
                            if android_path is not None:
                                provider_timings = getattr(routes, "health", {}).get(node, {}).get(
                                    "provider_timings", ())
                                for entry in provider_timings:
                                    if entry.get("provider") == "android" and entry.get("state") == "available":
                                        path_timing.record("discovery_provider_ms", entry.get("elapsed_ms"))
                                        break
                        else:
                            _, routes = (self.server.federation.discover_for_call(name) if callable(resolver)
                                         else self.server.federation.discover())
                            if measure:
                                discovery_ms = (time.monotonic_ns() - phase_start) // 1_000_000
                                phase_start = None
                        rejection_stage = "admission"
                        rejection_route = routes.get(name)
                        unavailable_scope = getattr(routes, "unavailable_scope", None)
                        if not has_exec and (
                            (name in routes and routes[name][3] == "execute")
                            or ("node" in arguments and callable(unavailable_scope)
                                and unavailable_scope(name, arguments) == "execute")
                        ):
                            return self.reject(401, scope="gway:execute")
                        unavailable = getattr(routes, "temporarily_unavailable", None)
                        if callable(unavailable) and unavailable(name, arguments, has_exec=has_exec):
                            return self.reject(503, failure_code="federation_unavailable")
                        if name not in routes:
                            return self.reject(403, reason="federated_route_missing")
                        if routes[name][1] == INTERNAL_SOURCE or (getattr(self.server, "artifact_api", None)
                                is not None and routes[name][1:3] == ("desktop", "capture")):
                            return self.reject(403, reason="internal_artifact_route")
                        if routes[name][3] == "execute" and not has_exec:
                            return self.reject(401, scope="gway:execute")
                        # Reuse the same authenticated route snapshot used for
                        # OAuth admission. A second discovery would introduce a
                        # transient availability/classification race inside one call.
                        from .mcp_principal_admission import owner_bound, verify_admission
                        scope = admitted_federated_scope(
                            self.server.federation, name, arguments, routes,
                            has_read=has_read, has_exec=has_exec)
                        options = {}
                        if owner_bound(routes[name][1]):
                            options["verified_principal"] = verify_admission(
                                self.server.registry, token, scope)
                        provider = routes[name][1]
                        from .arthexis_observation_relay import TOOL as observation_tool
                        if routes[name][1:3] == ("arthexis", observation_tool):
                            if not has_read or not has_exec or scope != "execute":
                                return self.reject(401, scope="gway:execute" if not has_exec else "gway:read")
                            options["observation_read_principal"] = verify_admission(
                                self.server.registry, token, "read")
                        from .financial_receipt import TOOL as financial_tool
                        if routes[name][1:3] == ("arthexis", financial_tool):
                            if not has_exec or scope != "execute" or self.server.execution is None:
                                return self.reject(401, scope="gway:execute")
                            from .financial_receipt import verify as verify_financial_receipt
                            principal = options["verified_principal"]
                            def read_financial_receipt(request_id):
                                def read_result(rid):
                                    if self.server.bridge_transport is not None:
                                        return self._bridge_node_tool("node_result", {"request_id": rid}, token)
                                    return self.server.execution.result(principal=principal, request_id=rid)
                                try:
                                    return verify_financial_receipt(execution=self.server.execution,
                                        principal=principal, request_id=request_id, result_reader=read_result)
                                except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, OSError):
                                    raise PermissionError("financial_receipt_unverified") from None
                            options["financial_receipt_reader"] = read_financial_receipt
                    rejection_stage = "forwarding"
                    from .agentops_invocation_trace import ingress
                    with ingress(provider, registry=self.server.registry,
                                 credential=token, scope=scope, rpc_id=payload.get("id")):
                        if measure:
                            phase = "forwarding"
                            phase_start = time.monotonic_ns()
                            outcome = "forwarding_failed"
                        profile_outcome = "transport_error"
                        if direct_provider == "agentops" and name == "agentops__status":
                            from .mcp_warm_status_ssh import status_scope
                            with status_scope():
                                selected = self.server.federation.direct_agentops_status()
                        elif direct_provider == "android" and name == "android__status":
                            selected = self.server.federation.direct_android_status()
                        elif direct_provider is not None:
                            selected = self.server.federation.direct_bounded_read(name, arguments)
                        else:
                            from .mcp_warm_navigation_ssh import navigation_scope
                            with navigation_scope(name, arguments, routes, authorized_scope=scope):
                                selected = self.server.federation.call(
                                    name, arguments, authorized_scope=scope,
                                    routes=routes, **options)
                        if measure:
                            forwarding_ms = (time.monotonic_ns() - phase_start) // 1_000_000
                            phase_start = None
                            outcome = "forwarded"
                rejection_stage = "response"
                from .mcp_gateway_federation import federated_tool_result
                result = federated_tool_result(selected, provider=provider)
                profile_outcome = (
                    "provider_error" if type(selected) is dict and selected.get("isError") is True else "ok")
                body = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                                   "result": {"resultType": "complete", **result}
                                   if version == "2026-07-28" else result},
                                  separators=(",", ":")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("MCP-Protocol-Version", version)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except PermissionError:
                return self.reject(403, reason="federated_permission_denied")
            except (OSError, subprocess.TimeoutExpired) as exc:
                # No retry of a tool call: execution outcome may be uncertain.
                from .mcp_provider_transport import ProviderUnavailable
                context = None
                if isinstance(exc, ProviderUnavailable):
                    context = _federated_rejection_context(
                        rejection_stage, name, detail=exc.code,
                        route=rejection_route, arguments=arguments)
                    context["target_node"] = exc.node
                    context["relay_request_id"] = exc.request_id
                return self.reject(503, failure_code="federation_unavailable",
                                   federation_context=context)
            except (RuntimeError, subprocess.CalledProcessError) as exc:
                from .mcp_provider_transport import ProviderSSHExit

                ssh_exit = isinstance(exc, (ProviderSSHExit, subprocess.CalledProcessError))
                context = _federated_rejection_context(
                    rejection_stage, name, detail="ssh_exit" if ssh_exit else "runtime_error",
                    route=rejection_route, arguments=arguments)
                if ssh_exit:
                    context["ssh_exit_status"] = exc.returncode
                if isinstance(exc, ProviderSSHExit):
                    context["target_node"] = exc.node
                    context["relay_request_id"] = exc.request_id
                    if exc.reply_state is not None:
                        context["reply_state"] = exc.reply_state
                    if exc.ssh_hint is not None:
                        context["ssh_hint"] = exc.ssh_hint
                    if exc.reply_exit:
                        # A complete matching reply proves only that the node
                        # emitted an envelope. Never return it after SSH fails.
                        context["detail"] = "ssh_reply_exit"
                        return self.reject(503, failure_code="federation_unavailable",
                                           federation_context=context)
                return self.reject(403, reason="federated_transport_failure",
                                   federation_context=context)
            except (ValueError, TypeError, KeyError) as exc:
                return invalid_rejection(exc)
            finally:
                if timing_token is not None:
                    path_timing.stop(timing_token)
                if measure:
                    if phase_start is not None:
                        elapsed = (time.monotonic_ns() - phase_start) // 1_000_000
                        if phase == "discovery":
                            discovery_ms = elapsed
                            outcome = "discovery_failed"
                        else:
                            forwarding_ms = elapsed
                perf.finish(profile, profile_outcome, discovery_ms, forwarding_ms)
                if route_diagnostic:
                    try:
                        _log_directed_routing_timing(discovery_ms, forwarding_ms, outcome,
                                                     android_path=android_path)
                    except OSError:
                        pass  # diagnostics must never change request behavior
        # Forward only to a fixed private endpoint; never forward client headers.
        headers = {"Authorization": "Bearer " + self.server.backend_token,
                   "X-Gway-Caller-Scope": "execute" if has_exec else "read",
                   "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2025-03-26"}
        req = Request(self.server.upstream, raw, headers, method="POST")
        try:
            timeout = DISCOVERY_TIMEOUT if payload["method"] in {
                "initialize", "tools/list", "notifications/initialized"} else UPSTREAM_TIMEOUT
            with self.server.opener.open(req, timeout=timeout) as response:
                status = response.status
                body = response.read(MAX_RESPONSE + 1)
                typ = response.headers.get("Content-Type", "application/json")
        except HTTPError as exc:
            status, body, typ = exc.code, b"", "application/json"
            exc.close()
        except (OSError, URLError):
            if payload["method"] in {"initialize", "tools/list", "notifications/initialized"}:
                return self._offline_backend(payload, version)
            return self.reject(502, failure_code="upstream_unavailable")
        except ValueError as exc:
            if payload["method"] == "tools/list":
                return self.reject_catalog("backend_request", exc)
            return self.reject(502)
        if len(body) > MAX_RESPONSE:
            if payload["method"] == "tools/list":
                return self.reject_catalog("backend_size")
            return self.reject(502)
        if status not in (200, 202):
            if payload["method"] == "tools/list":
                return self.reject_catalog("backend_status", upstream_status=status)
            return self.reject(502)
        if status == 200 and payload["method"] == "tools/list":
            # Merge the seven existing private tools with two Watchtower-local
            # registry views. Do not let upstream override or shadow them.
            try:
                upstream_payload = json.loads(body)
                result = upstream_payload["result"]
                backend_tools = result["tools"]
            except (ValueError, TypeError, KeyError) as exc:
                return self.reject_catalog("backend_decode", exc)
            try:
                result["tools"], _ = effective_catalog(
                    backend_tools, federation=self.server.federation,
                    execution=self.server.execution, activity_feed=getattr(self.server, "activity_feed", None),
                    artifact_api=getattr(self.server, "artifact_api", None))
                body = json.dumps(upstream_payload, separators=(",", ":")).encode()
            except (ValueError, TypeError, KeyError, UnicodeError, OSError, RuntimeError, TimeoutError) as exc:
                return self.reject_catalog("catalog_compose", exc)
            if len(body) > MAX_RESPONSE:
                return self.reject_catalog("catalog_size")
        if adapt_modern and status == 200:
            try:
                upstream_payload = json.loads(body)
                if type(upstream_payload) is not dict:
                    raise ValueError("not an RPC reply")
                result = upstream_payload.get("result")
                if type(result) is dict and "resultType" not in result:
                    upstream_payload["result"] = {"resultType": "complete", **result}
                body = json.dumps(upstream_payload, separators=(",", ":")).encode()
                typ = "application/json"
            except (ValueError, UnicodeError):
                return self.reject(502)
        self.send_response(status)
        self.send_header("Content-Type", typ)
        self.send_header("MCP-Protocol-Version", version)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

class GatewayServer(ThreadingHTTPServer):
    """Use the existing serve_forever loop for bounded idle artifact expiry."""

    def service_actions(self):
        api = getattr(self, "artifact_api", None)
        if api is None:
            return
        now = time.monotonic()
        if now < getattr(self, "_artifact_purge_after", 0):
            return
        self._artifact_purge_after = now + 60
        try:
            api.store.purge()
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            # Expiry is already enforced on every object access.
            print("artifact_purge_deferred", file=sys.stderr, flush=True)


def make_server(address, registry, upstream, backend_token, *, execution=None, bridge_sessions=None, bridge_transport=None, approved_sources=None, federation=None, lcd_sound_ingress_enabled=False, lcd_sound_dispatch=None, lcd_sound_grants_loader=None, activity_feed=None, health_probe_enabled=False, artifact_api=None, operator_requests=None):
    from urllib.parse import urlsplit
    parsed = urlsplit(upstream)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.path != "/mcp" or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("private_loopback_upstream_required")
    if address[0] != "127.0.0.1":
        raise ValueError("loopback_bind_required")
    if not backend_token:
        raise ValueError("backend_secret_required")
    server = GatewayServer(address, Handler)
    # Policy is supplied by trusted provisioning, never learned from the upstream response.
    approved_sources = {} if approved_sources is None else dict(approved_sources)
    for name, tool in approved_sources.items():
        if (type(name) is not str or "__" not in name or name in ALLOWED_TOOLS
                or type(tool) is not dict or tool.get("name") != name
                or type(tool.get("annotations")) is not dict
                or tool["annotations"].get("readOnlyHint") is not True
                or tool["annotations"].get("destructiveHint") is True):
            raise ValueError("invalid approved source policy")
    if type(lcd_sound_ingress_enabled) is not bool:
        raise ValueError("invalid LCD/Sound ingress activation")
    if type(health_probe_enabled) is not bool:
        raise ValueError('invalid probe activation')
    server.health_probe_enabled=health_probe_enabled
    server.operator_requests = operator_requests
    server.activity_feed = activity_feed
    server.artifact_api = artifact_api
    server.lcd_sound_ingress_enabled = lcd_sound_ingress_enabled
    server.lcd_sound_dispatch = lcd_sound_dispatch
    server.lcd_sound_grants_loader = lcd_sound_grants_loader
    server.approved_sources = approved_sources
    server.federation = federation
    server.registry = registry
    server.execution = execution
    if bridge_transport is not None and bridge_sessions is None:
        raise ValueError("bridge transport requires session manager")
    server.bridge_sessions = bridge_sessions
    server.bridge_transport = bridge_transport
    server.upstream = upstream
    server.backend_token = backend_token
    server.opener = build_opener(NoRedirect())
    return server

def main():
    from argparse import ArgumentParser
    parser = ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--port", type=int, default=19010)
    parser.add_argument("--upstream", default="http://127.0.0.1:19011/mcp")
    args = parser.parse_args()
    token = os.environ.get("GWAY_MCP_BACKEND_BEARER", "")
    execution = None
    if os.environ.get("GWAY_MCP_EXEC_ENABLED") == "1":
        from .watchtower_exec_service import load_service
        execution = load_service()
    federation = None
    routing_mode = os.environ.get("GWAY_MCP_NODE_ROUTING", "legacy")
    if routing_mode not in ("legacy", "canonical-with-aliases", "canonical"):
        raise ValueError("invalid MCP node routing mode")
    if execution is not None:
        from .mcp_gateway_federation import FederatedProviders
        from .mcp_provider_transport import ProviderTransport
        transport = execution.relay.transport
        federation = FederatedProviders(
            transport=ProviderTransport(
                transport, abb_read_enabled=(
                    routing_mode != "legacy"
                    and os.environ.get("GWAY_MCP_ABB_CSMS_READ_ENABLED") == "1")),
            nodes=lambda: tuple(transport.transports) if hasattr(transport, "transports")
            else (transport.node.node,),
            canonical=routing_mode != "legacy",
            legacy_aliases=routing_mode != "canonical")
    policy_path = os.environ.get("GWAY_MCP_SOURCE_POLICY")
    policy_sha = os.environ.get("GWAY_MCP_SOURCE_POLICY_SHA256")
    if bool(policy_path) != bool(policy_sha):
        raise ValueError("incomplete source policy configuration")
    approved_sources = None
    if policy_path and federation is None:
        from .mcp_source_policy import load_source_policy
        from .mcp_source_registry import compose_source_catalog
        registrations, approved = load_source_policy(
            policy_path, expected_sha256=policy_sha)
        catalog = compose_source_catalog([], registrations, approved)
        approved_sources = {tool["name"]: tool for tool in catalog}
    # Intentional opt-in: production service files do not set this switch.
    # Require the existing execute transport and an already published,
    # root-owned source grant before opening the extra loopback-only route.
    ingress_switch = os.environ.get("GWAY_LCD_SOUND_INGRESS_ENABLED", "0")
    if ingress_switch not in ("0", "1"):
        raise ValueError("invalid LCD/Sound ingress activation flag")
    ingress_enabled = ingress_switch == "1"
    if ingress_enabled:
        if execution is None:
            raise PermissionError("LCD/Sound ingress needs pinned execution relay")
        from .lcd_sound_grant_store import load_operator_grants
        load_operator_grants()  # fail at startup for missing/unsafe grants
    verifier = BearerVerifier(args.database)
    feed_switch = os.environ.get("GWAY_ACTIVITY_FEED_ENABLED", "0")
    if feed_switch not in ("0", "1"):
        raise ValueError("invalid Activity Feed activation flag")
    activity_feed = None
    if feed_switch == "1":
        from .activity_feed_http import ActivityFeedAPI, load_feed_grants
        from .activity_feed import ActivityFeedStore
        from pathlib import Path
        feed_path = Path(os.environ.get("GWAY_ACTIVITY_FEED_DATABASE", ""))
        if (not feed_path.is_absolute() or ".." in feed_path.parts
                or feed_path.resolve() == Path(args.database).resolve()):
            raise ValueError("dedicated absolute Activity Feed database required")
        if os.environ.get("GWAY_ACTIVITY_FEED_REQUIRE_VOLUME") == "1":
            from .activity_feed_maintenance import check_volume
            from . import activity_feed_local
            try:
                check_volume(feed_path.parent, "central")
                load_feed_grants()
                store = ActivityFeedStore(feed_path)
                activity_feed_local.ready(store)
                activity_feed_local.bind(store)
                activity_feed = ActivityFeedAPI(store, verifier, load_feed_grants)
            except (OSError, ValueError, RuntimeError, __import__("sqlite3").Error):
                print("activity_feed_unavailable", file=sys.stderr, flush=True)
                # A missing mount or unsafe grant must never disable existing MCP.
                activity_feed = None
        else:
            load_feed_grants()  # fail closed before creating storage
            activity_feed = ActivityFeedAPI(ActivityFeedStore(feed_path), verifier, load_feed_grants)
    mobile_push = None
    if os.environ.get("GWAY_MOBILE_FCM_ENABLED") == "1" and activity_feed is not None:
        from .mobile_feed_push import FcmSender, PushRelay
        try:
            mobile_push = PushRelay(
                "/var/lib/gwayfeed/mobile-push/installations.sqlite3", activity_feed.store,
                FcmSender(os.environ.get("GWAY_MOBILE_FCM_PROJECT", "")),
                canary_binding=os.environ.get("GWAY_MOBILE_FCM_CANARY_BINDING"))
        except Exception:
            # Fail closed without logging credentials or blocking the existing Feed.
            print("mobile_feed_push_unavailable", file=sys.stderr, flush=True)
    operator_requests = None
    request_switch = os.environ.get("GWAY_OPERATOR_REQUESTS_ENABLED", "0")
    if request_switch not in ("0", "1"):
        raise ValueError("invalid operator request activation flag")
    if request_switch == "1":
        from pathlib import Path
        from .operator_requests import OperatorRequestStore
        from .operator_requests_http import OperatorRequestAPI, load_request_grants
        try:
            request_path = Path(os.environ.get("GWAY_OPERATOR_REQUESTS_DATABASE", ""))
            if (not request_path.is_absolute() or ".." in request_path.parts
                    or request_path.resolve() == Path(args.database).resolve()
                    or (activity_feed is not None and request_path.resolve() == activity_feed.store.path.resolve())):
                raise ValueError("dedicated operator request database required")
            if os.environ.get("GWAY_OPERATOR_REQUESTS_REQUIRE_VOLUME") == "1":
                from .activity_feed_maintenance import check_volume
                root = Path("/var/lib/gwayfeed")
                if request_path != root / "operator-requests" / "requests.sqlite3":
                    raise ValueError("unexpected operator request volume path")
                check_volume(root, "central")
                if request_path.parent.resolve() != request_path.parent or request_path.parent.stat().st_dev != root.stat().st_dev:
                    raise PermissionError("operator request directory not on private volume")
                if activity_feed is None:
                    raise RuntimeError("existing private feed volume not ready")
            load_request_grants()
            from .mobile_feed_read import verify_mobile_key
            from .activity_feed_http import load_feed_grants
            operator_requests = OperatorRequestAPI(OperatorRequestStore(request_path), verifier,
                mobile_verify=verify_mobile_key, feed_grants=load_feed_grants)
        except (OSError, ValueError, RuntimeError, __import__("sqlite3").Error):
            print("operator_requests_unavailable", file=sys.stderr, flush=True)
    artifact_api = None
    artifact_switch = os.environ.get("GWAY_ARTIFACT_STORE_ENABLED", "0")
    if artifact_switch not in ("0", "1"):
        raise ValueError("invalid artifact activation flag")
    if artifact_switch == "1":
        if federation is None:
            raise PermissionError("artifact store requires existing pinned relay")
        from .artifact_store import ArtifactStore
        from .artifact_mcp import ArtifactAPI
        from pathlib import Path
        try:
            import PIL.Image
            root = Path("/var/lib/gway-mcp-exec/artifacts")
            # No implicit directory creation at gateway startup: provisioning
            # owns this boundary. Failure leaves the existing MCP operational.
            if not root.is_dir():
                raise OSError("artifact volume absent")
            artifact_api = ArtifactAPI(ArtifactStore(root), verifier, federation.transport)
        except (ImportError, OSError, ValueError, RuntimeError, __import__("sqlite3").Error):
            print("artifact_store_unavailable", file=sys.stderr, flush=True)
    from .mcp_bridge_bootstrap import start_bridge
    import signal
    previous_term = signal.getsignal(signal.SIGTERM)

    def terminate(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    started = None
    outbound = None
    try:
        if os.environ.get("GWAY_AGENTOPS_STATUS_CHANNEL", "0") != "0":
            from .agentops_status_channel import start_listener
            try:
                outbound = start_listener(federation)
            except (KeyError, ValueError, OSError, subprocess.SubprocessError):
                print("agentops_status_channel_unavailable", file=sys.stderr, flush=True)
        # Keep SIGTERM pending until the newly created bridge has a cleanup owner.
        # The pending signal is delivered only after 'started' is assigned.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        try:
            started = start_bridge(verifier, execution=execution)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        options = {}
        if started is not None:
            _, _, sessions, transport = started
            options = {"bridge_sessions": sessions, "bridge_transport": transport}
        with make_server(("127.0.0.1", args.port), verifier, args.upstream,
                         token, execution=execution, approved_sources=approved_sources,
                         federation=federation,
                         lcd_sound_ingress_enabled=ingress_enabled, activity_feed=activity_feed,
                         health_probe_enabled=os.environ.get("GWAY_MCP_HEALTH_PROBE_ENABLED")=="1", artifact_api=artifact_api, operator_requests=operator_requests, **options) as service:
            service.mobile_feed_push = mobile_push
            from contextlib import nullcontext
            with mobile_push or nullcontext():
                service.serve_forever()
    finally:
        if outbound is not None:
            listener, thread = outbound
            listener.shutdown()
            listener.server_close()
            thread.join(timeout=5)
        if started is not None:
            bridge, thread, _, transport = started
            bridge.shutdown()
            bridge.server_close()
            thread.join(timeout=5)
        signal.signal(signal.SIGTERM, previous_term)

if __name__ == "__main__":
    main()
