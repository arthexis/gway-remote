"""Gateway tool declarations and read-only projections of live federation routes."""
import logging
import re

from . import mcp_catalog_diagnostics as catalog_diagnostics
from . import snapshot_doctor
from .activity_feed_mcp import FEED_NAMES, FEED_TOOLS
from .artifact_mcp import ARTIFACT_NAMES, ARTIFACT_TOOLS, INTERNAL_SOURCE
from .mcp_node_inspect import MAX_NODES, SECTIONS
from .mcp_federated_catalog import FederationError
from .mcp_catalog import ToolCatalogError
from .mcp_node_routing import ToolContractConflict
from .mcp_tool_scope import required_scope
from .node_metadata_mcp import METADATA_TOOL
from .node_file_upload import TOOL as UPLOAD_TOOL

_LOG = logging.getLogger(__name__)

ALLOWED_TOOLS = frozenset({"mcp_source_status", "watchtower_status",
    "node_list", "node_capabilities", "node_file_download", "node_file_upload", "node_exec_preview",
    "node_exec", "node_result", "node_cancel", "node_deploy", "node_deploy_status",
    "node_deploy_preview", "node_deploy_discovery", "workspace_inspect", "mcp_catalog_inspect", "node_exec_diagnostic", "node_metadata_set", "node_inspect"})

EXEC_TOOL_NAMES = frozenset({"node_file_upload", "node_exec", "node_result", "node_cancel", "node_deploy", "node_deploy_status", "node_exec_diagnostic", "node_metadata_set", "node_inspect"})


EXEC_SECURITY = {"securitySchemes": [{"type": "oauth2", "scopes": ["gway:execute"]}]}
READ_SECURITY = {"securitySchemes": [{"type": "oauth2", "scopes": ["gway:read"]}]}


_REQUEST_ID = {"type": "string", "pattern": "^[0-9a-f]{32}$",
               "minLength": 32, "maxLength": 32}
_NEW_REQUEST_ID = {
    **_REQUEST_ID,
    "description": "Generate 16 random bytes as 32 lowercase hex characters "
                   "(Python: secrets.token_hex(16)). Keep the same ID to reconcile this operation.",
}
_EXISTING_REQUEST_ID = {
    **_REQUEST_ID,
    "description": "Use the exact request_id from the original operation or receipt.",
}


EXEC_TOOLS = (
    {**UPLOAD_TOOL, "_meta": EXEC_SECURITY},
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
         "request_id": dict(_EXISTING_REQUEST_ID)},
         "required": ["request_id"], "additionalProperties": False}},
    {"name": "node_deploy", "_meta": EXEC_SECURITY,
     "description": "Start an allowlisted Ansible deployment on an attested node using a fixed root-owned service. Follow with node_deploy_status using the same request_id. No arbitrary shell, path, or options.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "application": {"type": "string"},
         "revision": {"type": "string", "enum": ["main"]},
         "request_id": dict(_NEW_REQUEST_ID)},
         "required": ["node", "application", "request_id"], "additionalProperties": False}},
    {"name": "node_deploy_status", "_meta": EXEC_SECURITY,
     "description": "Read the same deployment request_id. Inspect progress.outcome for verified revision and health. Never resubmit an uncertain start.",
     "inputSchema": {"type": "object", "properties": {
         "node": {"type": "string"},
         "application": {"type": "string"},
         "revision": {"type": "string", "enum": ["main"]},
         "request_id": dict(_EXISTING_REQUEST_ID)},
         "required": ["node", "application", "request_id"], "additionalProperties": False}},
    {"name":"node_exec", "_meta": EXEC_SECURITY, "description":"Run a command on an eligible node; return short job results inline, or a request_id for longer jobs.",
     "inputSchema":{"type":"object","properties":{
         "node":{"type":"string"},"command":{"type":"string","maxLength":4096},
         "request_id": dict(_NEW_REQUEST_ID),
         "wait_seconds":{"type":"integer","minimum":0,"maximum":10,"description":"Use 0 for a handle immediately after dispatch. Inline polling stops early when the response budget is low."},
         "profile":{"type":"string","enum":["standard","extended","auto"],
                    "description":"Asynchronous. Auto requires both minima and selects the smallest allowed profile. Omit for ordinary execution."},
         "min_runtime_seconds":{"type":"integer","minimum":1,"maximum":900,"description":"Auto only."},
         "min_memory_mib":{"type":"integer","minimum":1,"maximum":1024,"description":"Auto only."}},
         "required":["node","command","request_id"],"additionalProperties":False}},
    {"name":"node_result", "_meta": EXEC_SECURITY, "description":"Read output using the original request_id. For active jobs, pass progress.resume_cursor as the next integer byte offset. For completed pages, use cursor until null.",
     "inputSchema":{"type":"object","properties":{
         "request_id": dict(_EXISTING_REQUEST_ID),"cursor":{"type":"integer","minimum":0}},
         "required":["request_id"],"additionalProperties":False}},
    {"name":"node_cancel", "_meta": EXEC_SECURITY, "description":"Cancel the requester's remote job.",
     "inputSchema":{"type":"object","properties":{"request_id": dict(_EXISTING_REQUEST_ID)},
         "required":["request_id"],"additionalProperties":False}},
)

NODE_TOOLS = (
    {"name": "watchtower_status", "_meta": READ_SECURITY,
     "description": "Read Watchtower host resources and service states locally. No node or command.",
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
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


def scoped_tool(tool, scheme):
    """Mirror the standard securitySchemes top-level and in _meta for compatibility."""
    security = scheme["securitySchemes"]
    return {**tool, "securitySchemes": security,
            "_meta": {**tool.get("_meta", {}), "securitySchemes": security}}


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
    degraded = False
    if federation is not None:
        try:
            selected, routes = _discover_catalog(
                federation, builtins=private_tools + list(NODE_TOOLS) + list(EXEC_TOOLS) + list(FEED_TOOLS))
        except ToolContractConflict:
            # Catalog discovery normally withholds individual conflicts. A
            # strict discovery conflict retains the existing diagnostic path.
            raise
        except (FederationError, ToolCatalogError, ValueError, TypeError, KeyError):
            # Invalid federated declarations grant no routes. The validated
            # native catalog does not depend on any self-registered provider.
            # Do not reuse stale tools, change OAuth scopes or relax dispatch.
            degraded = True
            _LOG.warning("gway_mcp_catalog_degraded stage=federation_validation native_only=true")
            tools, routes = private_tools, {}
        else:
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
    if degraded:
        projection["partial"] = True
        projection["federation_status"] = "invalid_catalog"
    scoped = [scoped_tool(tool, EXEC_SECURITY if row["required_scope"] == "gway:execute"
                          else READ_SECURITY)
              for tool, row in zip(tools, projection["tools"])]
    return scoped, projection


def trusted_source_tool(tool):
    """Backend admits the provider; annotations declare the tool scope."""
    return (type(tool) is dict and type(tool.get('name')) is str
            and SOURCE_TOOL_NAME.fullmatch(tool['name']) is not None
            and type(tool.get('inputSchema')) is dict)
