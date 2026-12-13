"""Federated MCP catalog boundary: Watchtower accepts node declarations, not local providers.

Transport/authentication is supplied by the caller. This module never launches
a provider, opens a network connection, or selects a node OS account.
"""
import re

from .mcp_catalog import compose_catalog
from .mcp_tool_scope import required_scope
from .node_exec_contract import RELAY_ONLY_NODE, ABB_OCPP_READ_TOOLS, abb_provider_catalog_allowed, abb_drive_allowed

_NODE = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
_PROVIDER = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class FederationError(ValueError):
    pass


def catalog_from_nodes(builtins, node_catalogs):
    """Return (advertised tools, routing table) from authenticated node replies.

    node_catalogs is a mapping keyed by independently authenticated node ID.
    Reject malformed and conflicting tool names rather than trusting a provider
    to override built-ins or another node's tools.
    """
    if type(node_catalogs) is not dict:
        raise FederationError("invalid_node_catalogs")
    routes = {}
    declarations = []
    # Node-local provider IDs may repeat. Keep the historic gway-001 public
    # names stable; qualify all other nodes to prevent ambiguous dispatch.
    owners = set()
    for node, response in sorted(node_catalogs.items()):
        if type(node) is not str or not _NODE.fullmatch(node) or type(response) is not dict or set(response) != {"node", "providers"} or response["node"] != node or type(response["providers"]) is not list:
            raise FederationError("invalid_node_catalog")
        providers = response["providers"]
        if len(providers) > 32:
            raise FederationError("too_many_providers")
        for provider in providers:
            if type(provider) is not dict or not {"provider", "node", "revision", "status", "tools"} <= set(provider) or provider["node"] != node or provider["status"] not in ("available", "unavailable") or type(provider["revision"]) is not str:
                raise FederationError("invalid_provider")
            # No fallback: a receiver without read support fails closed.
            if ("supports_provider_read" in provider and
                    type(provider["supports_provider_read"]) is not bool):
                raise FederationError("invalid_provider_capability")
            if ("supports_provider_select" in provider and
                    type(provider["supports_provider_select"]) is not bool):
                raise FederationError("invalid_provider_capability")
            if ("supports_provider_select_tool" in provider and
                    type(provider["supports_provider_select_tool"]) is not bool):
                raise FederationError("invalid_provider_capability")
            source = provider["provider"]
            if type(source) is not str or not _PROVIDER.fullmatch(source):
                raise FederationError("invalid_provider")
            if type(provider["tools"]) is not list or len(provider["tools"]) > 64:
                raise FederationError("invalid_tools")
            if (node, source) in owners:
                raise FederationError("ambiguous_provider")
            owners.add((node, source))
            public_source = source if node == "gway-001" else node.replace("-", "_") + "_" + source
            if not _PROVIDER.fullmatch(public_source):
                raise FederationError("invalid_public_provider")
            if node == RELAY_ONLY_NODE and not abb_provider_catalog_allowed(provider):
                # Malformed ABB declarations cannot widen the exact allowed
                # source/tool scopes or withdraw healthy node routes.
                continue
            if provider["status"] != "available":
                continue
            for tool in provider["tools"]:
                if type(tool) is not dict or type(tool.get("name")) is not str or not _TOOL.fullmatch(tool["name"]):
                    raise FederationError("invalid_tool")
                if (type(tool.get("inputSchema")) is not dict
                        or tool["inputSchema"].get("type") != "object"):
                    raise FederationError("invalid_tool_schema")
                name = public_source + "__" + tool["name"]
                if name in routes:
                    raise FederationError("ambiguous_provider")
                routes[name] = (node, source, tool["name"], required_scope(tool),
                                provider.get("supports_provider_read") is True)
                declarations.append({**tool, "name": name})
    return compose_catalog(builtins, declarations), routes


def route_provider_call(routes, name, arguments, *, authorized_scope, invoke,
                        verified_principal=None, invoke_principal=None):
    """Invoke a trusted transport callback with node-owned provider identity.

    invoke(node, request, trusted_scope=...) must authenticate its node peer;
    never derive trusted_scope from untrusted request JSON.
    """
    if type(arguments) is not dict or name not in routes:
        raise FederationError("invalid_provider_call")
    from .mcp_node_routing import selected_route
    route, arguments = selected_route(routes[name], name, arguments)
    node, provider, tool, scope = route[:4]
    if scope == "execute" and authorized_scope != "execute":
        raise PermissionError("mcp_execute_scope_required")
    if authorized_scope not in ("read", "execute"):
        raise PermissionError("invalid_scope")
    # Reject unsupported reads instead of downgrading to an execute-shaped RPC.
    if authorized_scope == "read" and not (len(route) > 4 and route[4] is True):
        raise FederationError("provider_read_receiver_unsupported")
    if node == RELAY_ONLY_NODE and provider == "arthexis":
        if not abb_drive_allowed(provider, tool, authorized_scope) or not abb_drive_allowed(provider, tool, scope):
            raise PermissionError("ABB Drive route denied")
    elif node == RELAY_ONLY_NODE:
        if (provider != "ocpp" or tool not in ABB_OCPP_READ_TOOLS or scope != "read"
                or len(route) < 5 or route[4] is not True
                or verified_principal is not None):
            raise PermissionError("ABB provider route denied")
        # A caller possessing execute scope must still use the read RPC here.
        # The relay-only receiver never accepts provider_call for ABB.
        return invoke(node, {"operation": "provider_read", "provider": provider,
                             "tool": tool, "arguments": arguments}, trusted_scope="read")
    from .mcp_principal_admission import owner_bound, validate_principal, validate_owner_arguments
    if owner_bound(provider):
        principal = validate_principal(verified_principal)
        validate_owner_arguments(arguments)
        if not callable(invoke_principal):
            raise FederationError("principal_bound_transport_unavailable")
        return invoke_principal(node, {"provider": provider, "tool": tool,
                                       "arguments": arguments},
                                trusted_scope=authorized_scope,
                                verified_principal=principal)
    if verified_principal is not None:
        raise FederationError("unexpected_provider_principal")
    operation = "provider_read" if authorized_scope == "read" else "provider_call"
    return invoke(node, {"operation": operation, "provider": provider,
                         "tool": tool, "arguments": arguments},
                  trusted_scope=authorized_scope)
