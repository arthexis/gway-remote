"""Node-owned MCP provider discovery and invocation.

This module runs on the enrolled node, never on Watchtower. The authenticated
node transport must supply the caller's effective scope; arguments cannot
upgrade authorization. Provider registrations are operator-provisioned.
"""
from .mcp_source_policy import classify_source_catalog
from dataclasses import replace
import time
import os
if os.name != "nt":
    import pwd
from .mcp_source_stdio import SourceProtocolError, call_source_tool, list_source_tools
from .mcp_tool_scope import required_scope


class NodeProviderError(RuntimeError):
    def __init__(self, code, *, provider=None, stage="dispatch", retryable=False):
        self.code = code
        self.provider = provider
        self.stage = stage
        self.retryable = retryable
        super().__init__(code)

    def as_dict(self):
        return {"code": self.code, "provider": self.provider,
                "stage": self.stage, "retryable": self.retryable}


def _node_registration(registration):
    """Run every provider as the node service account, never a provider account.

    The legacy run_as field is retained in the registry wire format for
    compatibility, but it cannot select a different OS identity here.
    """
    if os.name == "nt":
        if registration.source_id != "tabletop" or registration.run_as != "current_user":
            raise NodeProviderError("invalid_provider")
        return registration
    if os.geteuid() == 0:
        raise NodeProviderError("root_execution_forbidden",
                                provider=registration.source_id)
    return replace(registration, run_as=pwd.getpwuid(os.geteuid()).pw_name)


def _registration(registrations, provider):
    if type(provider) is not str or not provider:
        raise NodeProviderError("invalid_provider")
    matching = [r for r in registrations if r.source_id == provider and r.enabled]
    if len(matching) != 1:
        raise NodeProviderError("provider_not_registered", provider=provider)
    return matching[0]


def _catalog(registration, requested_tool=None):
    registration = _node_registration(registration)
    try:
        options = {"requested_tool": requested_tool} if requested_tool is not None else {}
        return classify_source_catalog(registration, list_source_tools(registration, **options))
    except SourceProtocolError as exc:
        raise NodeProviderError(exc.code, provider=registration.source_id,
                                stage=exc.stage, retryable=exc.retryable) from exc
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        raise NodeProviderError("provider_unavailable", provider=registration.source_id,
                                stage="discovery", retryable=True) from exc


# Start the long-tail providers early on full discovery (#820). This is
# scheduling only. No provider, permission or cached result is added here.
_EARLY_START = {"odoo": 0, "ocpp": 1, "webos": 2, "liturgia": 3}


def _project_declared_catalog(providers, path):
    """Restrict existing discovery with an opt-in, local SQLite snapshot.

    The database supplies no executable, arguments, principal, scope upgrade,
    or new route. Undeclared installed providers remain visible during migration.
    A withdrawn or mismatching declaration cannot advertise a tool. A failed
    snapshot suppresses only the federated list, not native node operations.
    """
    import sqlite3
    from .provider_declaration_store import list_declarations, open_declaration_fixture

    try:
        with open_declaration_fixture(path, read_only=True) as db:
            db.execute("BEGIN")
            known = {row[0] for row in db.execute("SELECT source_id FROM providers")}
            current = {row["source_id"]: row for row in list_declarations(db)}
    except (OSError, ValueError, sqlite3.Error):
        for entry in providers:
            entry["tools"] = []
        return
    for entry in providers:
        source = entry["provider"]
        if source not in known:
            continue
        declared = current.get(source)
        if declared is None or declared["revision"] != entry["revision"]:
            entry["tools"] = []
            continue
        allowed = {row["tool_name"]: row["declared_scope"] for row in declared["tools"]}
        entry["tools"] = [tool for tool in entry["tools"]
                          if allowed.get(tool["name"]) == required_scope(tool)]


def provider_list(registrations, *, node_id, selection=None, requested_tool=None):
    """Discover all locally registered providers, isolating individual failures."""
    if type(node_id) is not str or not node_id:
        raise NodeProviderError("invalid_node")
    if requested_tool is not None:
        from .mcp_provider_selection import validate_tool_hint
        validate_tool_hint(selection, requested_tool)
    if selection is not None:
        from .mcp_provider_selection import validate_selection
        selection = validate_selection(selection)
    enabled = tuple(registration for registration in registrations if registration.enabled
                    and (selection is None or registration.source_id in selection))
    def discover(registration):
        started = time.monotonic()
        try:
            catalog = (_catalog(registration, requested_tool) if requested_tool is not None
                       else _catalog(registration))
            entry = {
                "provider": registration.source_id, "node": node_id,
                "revision": registration.revision, "status": "available",
                "supports_provider_read": True,
                "tools": catalog["read"] + catalog["execute_required"],
            }
        except NodeProviderError as exc:
            entry = {
                "provider": registration.source_id, "node": node_id,
                "revision": registration.revision, "status": "unavailable",
                "tools": [], "error": exc.as_dict(),
            }
        entry["supports_provider_select"] = True
        if registration.source_id == "odoo":
            entry["supports_provider_select_tool"] = True
        entry["discovery_ms"] = int((time.monotonic() - started) * 1000)
        return entry

    # Independent stdio sessions, no shared mutable provider environment.
    # Limit process startup concurrency on small nodes; preserve input order.
    batch_started = time.monotonic()
    if len(enabled) <= 1:
        providers = [discover(registration) for registration in enabled]
    else:
        from concurrent.futures import ThreadPoolExecutor

        order = list(range(len(enabled)))
        if selection is None and len(enabled) > 3:
            order.sort(key=lambda i: _EARLY_START.get(enabled[i].source_id, len(_EARLY_START)))
        with ThreadPoolExecutor(max_workers=min(3, len(enabled))) as pool:
            pending = {i: pool.submit(discover, enabled[i]) for i in order}
            providers = [pending[i].result() for i in range(len(enabled))]
    # Opt-in on the local service only; no RPC argument can select a database.
    declaration_db = os.environ.get("GWAY_PROVIDER_DECLARATION_DB")
    if declaration_db:
        _project_declared_catalog(providers, declaration_db)
    # Keep the outer wire envelope unchanged for older gateways.
    batch_ms = int((time.monotonic() - batch_started) * 1000)
    for entry in providers:
        entry["discovery_batch_ms"] = batch_ms
    return {"node": node_id, "providers": providers}


def provider_call(registrations, *, provider, tool, arguments, authorized_scope,
                  invocation_id=None, verified_principal=None, android_single_session=False,
                  ssh_deadline=None):
    """Revalidate a declaration and enforce permissions on the owning node."""
    if authorized_scope not in ("read", "execute"):
        raise NodeProviderError("permission_denied", provider=provider)
    if type(tool) is not str or not tool or type(arguments) is not dict:
        raise NodeProviderError("invalid_arguments", provider=provider)
    from .mcp_principal_admission import owner_bound, validate_principal, validate_owner_arguments
    if owner_bound(provider):
        if verified_principal is None:
            raise NodeProviderError("principal_bound_transport_required", provider=provider)
        validate_principal(verified_principal)
        validate_owner_arguments(arguments)
    elif verified_principal is not None:
        raise NodeProviderError("unexpected_provider_principal", provider=provider)
    registration = _registration(registrations, provider)
    from .android_path_timing import expected_scope as android_scope
    required_android_scope = (android_scope(tool, arguments)
                              if android_single_session and provider == "android" else None)
    if required_android_scope == "execute" and authorized_scope != "execute":
        raise NodeProviderError("permission_denied", provider=provider)
    # Keep sensitive Android scenarios and other mutations on the original
    # two-session path. Simple status/navigation has one fresh live catalog.
    live_catalog = (required_android_scope is not None
                    or (registration.source_id == "android" and tool == "release_status"
                        and not arguments and authorized_scope == "read")
                    or (registration.source_id == "agentops" and tool in ("status", "issues", "assignment_candidates")
                        and authorized_scope == "read")
                    or registration.source_id in ("ocpp", "repo", "webos")
                    or (registration.source_id == "odoo" and tool in (
                        "crm_stage_list", "crm_team_list", "crm_opportunity_get",
                        "crm_opportunity_search", "crm_receipt_status", "currency_list",
                        "customer_get", "customer_search", "product_get", "product_search",
                        "quotation_get", "quotation_search", "quotation_pdf",
                        "purchase_order_get", "purchase_order_search", "tax_list",
                        "uom_list", "pricelist_list")))
    declaration = None
    if not live_catalog:
        catalog = (_catalog(registration, tool) if registration.source_id == "odoo"
                   else _catalog(registration))
        matching = [t for t in catalog["read"] + catalog["execute_required"]
                    if t["name"] == tool]
        if len(matching) != 1:
            raise NodeProviderError("tool_not_found", provider=provider)
        declaration = matching[0]
        if required_scope(declaration) == "execute" and authorized_scope != "execute":
            raise NodeProviderError("permission_denied", provider=provider)
    try:
        from .mcp_provider_deadlines import stdio_timeout
        options = {"authorized_scope": authorized_scope}
        if live_catalog:
            options["live_catalog"] = True
        if required_android_scope is not None:
            options["expected_scope"] = required_android_scope
        if verified_principal is not None:
            options["verified_principal"] = verified_principal
        if invocation_id is not None:
            options["invocation_id"] = invocation_id
        timeout = stdio_timeout(registration.source_id, tool, authorized_scope, ssh_deadline)
        if timeout is not None:
            options["timeout"] = timeout
        return call_source_tool(_node_registration(registration), tool, arguments, declaration,
                                **options)
    except SourceProtocolError as exc:
        if (provider == "android" and tool == "scenario_run" and authorized_scope == "execute"
                and exc.code not in ("permission_denied", "tool_declaration_changed",
                                     "invalid invocation id", "invalid tool timeout")):
            from .android_execution_contract import uncertain_result
            code = "provider_timeout" if exc.code == "provider_timeout" else "provider_execution_uncertain"
            return uncertain_result(arguments, invocation_id, code)
        raise NodeProviderError(exc.code, provider=provider, stage=exc.stage,
                                retryable=exc.retryable) from exc
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        if provider == "android" and tool == "scenario_run" and authorized_scope == "execute":
            from .android_execution_contract import uncertain_result
            return uncertain_result(arguments, invocation_id, "provider_execution_uncertain")
        raise NodeProviderError("provider_unavailable", provider=provider,
                                stage="execution", retryable=True) from exc

def dispatch_node_provider_request(registrations, request, *, node_id, trusted_scope,
                                   invocation_id=None, ssh_deadline=None):
    """RPC entrypoint for an authenticated node transport.

    The transport MUST derive trusted_scope from its authenticated peer and
    MUST NOT accept it from request payload. Never shell out from Watchtower.
    """
    if type(request) is not dict or set(request) - {"operation", "provider", "tool", "arguments", "providers"}:
        raise NodeProviderError("invalid_request")
    operation = request.get("operation")
    if operation == "provider_list":
        if set(request) != {"operation"}:
            raise NodeProviderError("invalid_request")
        return provider_list(registrations, node_id=node_id)
    if operation == "provider_select_tool":
        if set(request) != {"operation", "providers", "tool"} or trusted_scope != "read":
            raise NodeProviderError("invalid_request")
        from .mcp_provider_selection import validate_tool_hint
        hint = validate_tool_hint(request["providers"], request["tool"])
        return provider_list(registrations, node_id=node_id,
                             selection=request["providers"], requested_tool=hint)
    if operation == "provider_select":
        if set(request) != {"operation", "providers"} or trusted_scope != "read":
            raise NodeProviderError("invalid_request")
        from .mcp_provider_selection import validate_selection
        selection = validate_selection(request["providers"])
        return provider_list(registrations, node_id=node_id, selection=list(selection))
    if operation == "provider_call":
        if set(request) != {"operation", "provider", "tool", "arguments"}:
            raise NodeProviderError("invalid_request")
        options = {"authorized_scope": trusted_scope}
        if ssh_deadline is not None:
            options["ssh_deadline"] = ssh_deadline
        if node_id == "gway-001" and request["provider"] == "android":
            options["android_single_session"] = True
        if invocation_id is not None:
            options["invocation_id"] = invocation_id
        return provider_call(registrations, provider=request["provider"],
                             tool=request["tool"], arguments=request["arguments"], **options)
    raise NodeProviderError("unknown_operation")
