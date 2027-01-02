"""Provider RPC adapter over the existing pinned Watchtower-to-node SSH channel.

No additional key, listener, or shell execution. OAuth scope is checked by
Watchtower before the request enters this operator-pinned channel.
"""
import secrets
import subprocess
import time

from .watchtower_exec_transport import WindowsDeliveryUncertain, pinned_transport
from .mcp_perf_profile import transport as record_transport
from .mcp_provider_deadlines import ssh_read_deadline
from .mcp_provider_delivery import ProviderSSHExit
from .node_exec_contract import (RELAY_ONLY_NODE, ABB_PROVIDER_READ_OPERATIONS,
                                 ABB_ARTHEXIS_TRANSIENT_ERRORS, abb_provider_scope_allowed)


class ProviderUnavailable(OSError):
    """Correlated owner RPC failure; its execution outcome may be uncertain."""

    def __init__(self, node, request_id, code):
        super().__init__("owner_provider_unavailable")
        self.node = node
        self.request_id = request_id
        self.code = code


class ProviderTransport:
    def __init__(self, execution_transport, *, abb_read_enabled=False):
        self.execution_transport = execution_transport
        self.abb_read_enabled = abb_read_enabled is True

    def supports_discovery(self, node):
        # Project the actual transport policy, not a new permission grant.
        return (node != RELAY_ONLY_NODE or
                self.abb_read_enabled and 'provider_list' in ABB_PROVIDER_READ_OPERATIONS)

    def invoke_principal(self, node, request, *, trusted_scope, verified_principal):
        from .mcp_owner_bound_wire import make_payload
        if node == RELAY_ONLY_NODE and (not self.supports_discovery(node) or
                not abb_provider_scope_allowed(request["provider"], request["tool"],
                                               trusted_scope, owner_bound=True)):
            raise PermissionError("ABB owner provider route denied")
        payload = make_payload(node, request, trusted_scope, verified_principal,
                               secrets.token_hex(16))
        record_transport("ssh")
        try:
            response = pinned_transport(self.execution_transport, node).invoke(payload)
        except subprocess.CalledProcessError as exc:
            # A bare SSH exit is not a verified provider outage. Preserve the
            # existing denial, but correlate it to the reserved relay request.
            raise ProviderSSHExit(node, payload["request_id"], exc.returncode) from None
        if (node == RELAY_ONLY_NODE and abb_provider_scope_allowed(request["provider"], request["tool"], trusted_scope, owner_bound=True)
                and type(response) is dict and set(response) == {"node", "request_id", "error"}
                and response["node"] == node and response["request_id"] == payload["request_id"]
                and type(response["error"]) is str and response["error"] in ABB_ARTHEXIS_TRANSIENT_ERRORS):
            raise ProviderUnavailable(node, payload["request_id"], response["error"])
        if (type(response) is not dict or response.get("node") != node
                or response.get("request_id") != payload["request_id"]
                or "result" not in response):
            raise ValueError("uncorrelated_owner_response")
        return response["result"]

    def invoke(self, node, request, *, trusted_scope):
        if not self.supports_discovery(node):
            raise PermissionError("ABB provider read is not enabled")
        if trusted_scope not in ("read", "execute"):
            raise PermissionError("invalid provider scope")
        if type(request) is not dict or request.get("operation") not in ("provider_list", "provider_select", "provider_select_tool", "provider_call", "provider_read"):
            raise ValueError("invalid provider operation")
        operation = request["operation"]
        if set(request) != ({"operation"} if operation == "provider_list"
                               else {"operation", "providers"} if operation == "provider_select"
                               else {"operation", "providers", "tool"} if operation == "provider_select_tool"
                               else {"operation", "provider", "tool", "arguments"}):
            raise ValueError("invalid provider request")
        if operation in ("provider_call", "provider_read") and type(request["arguments"]) is not dict:
            raise ValueError("invalid provider arguments")
        if operation in ("provider_select", "provider_select_tool"):
            from .mcp_provider_selection import validate_selection, validate_tool_hint
            validate_selection(request["providers"])
            if operation == "provider_select_tool":
                validate_tool_hint(request["providers"], request["tool"])
            if trusted_scope != "read":
                raise PermissionError("selection requires read-only admission")
        if operation == "provider_read" and trusted_scope != "read":
            raise PermissionError("read operation requires read-only admission")
        if operation == "provider_call" and trusted_scope != "execute":
            raise PermissionError("provider_call requires execute admission")
        from .agentops_invocation_trace import current_id, event
        traced = request.get("provider") == "agentops" and operation != "provider_list"
        rid = (current_id() if traced else None) or secrets.token_hex(16)
        payload = {"operation": operation, "node": node, "request_id": rid}
        if traced:
            event("transport", rid, node=node, tool=request["tool"], scope=trusted_scope, transport="ssh")
        if operation in ("provider_call", "provider_read"):
            payload.update({key: request[key] for key in ("provider", "tool", "arguments")})
        if operation in ("provider_select", "provider_select_tool"):
            payload["providers"] = request["providers"]
            if operation == "provider_select_tool":
                payload["tool"] = request["tool"]
        transport = pinned_transport(self.execution_transport, node)
        started = time.monotonic()
        scenario = (operation == "provider_call" and request.get("provider") == "android"
                    and request.get("tool") == "scenario_run")
        try:
            if operation in ("provider_read", "provider_call"):
                record_transport("ssh")
            response = transport.invoke(payload)
            if (operation in ("provider_read", "provider_call")
                    and ssh_read_deadline(request["provider"], request["tool"]) is not None
                    and response == {"node": node, "request_id": rid, "error": "provider_timeout"}):
                raise TimeoutError("provider_stdio_timeout")
            if (operation == "provider_read" and type(response) is dict
                    and response in ({"node": node, "request_id": rid, "error": "provider_unavailable"},
                                     {"node": node, "request_id": rid, "error": "provider_timeout"})):
                raise ProviderUnavailable(node, rid, response["error"])
            if type(response) is not dict or "result" not in response:
                raise ValueError("invalid provider response")
            if (scenario or traced) and (response.get("request_id") != payload["request_id"]
                             or response.get("node") != node):
                raise ValueError("invalid scenario response identity")
            result = response["result"]
            if traced:
                event("returned", rid, node=node, tool=request["tool"])
        except WindowsDeliveryUncertain:
            import json
            return {"isError": True, "content": [{"type": "text", "text": json.dumps({
                "error": "outcome_unknown", "request_id": rid, "retryable": False,
            })}]}
        except PermissionError:
            if traced:
                event("uncertain", rid, node=node, tool=request["tool"])
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            if traced:
                event("uncertain", rid, node=node, tool=request["tool"])
            if not scenario:
                if (operation in ("provider_read", "provider_call")
                        and isinstance(exc, subprocess.CalledProcessError)):
                    raise ProviderSSHExit(node, rid, exc.returncode) from None
                raise
            from .android_execution_contract import uncertain_result
            code = ("transport_timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
                    else "transport_execution_uncertain")
            return uncertain_result(request["arguments"], payload["request_id"], code)
        if request.get("provider") == "android":
            from . import android_path_timing as timing
            if (timing.targeted(node, "android", request.get("tool"), request.get("arguments"))
                    and response.get("node") == node and response.get("request_id") == rid):
                timing.record("forward_transport_ms", int((time.monotonic() - started) * 1000))
                timing.merge(response.get("android_timing"), timing.NODE_FIELDS)
        if request.get("provider") == "android" and request.get("tool") == "scenario_run":
            from .android_invocation_trace import annotate_transport
            # The pinned transport already authenticates node and request ID.
            # Report correlation only on an actual matching envelope.
            if response.get("request_id") == payload["request_id"] and response.get("node") == node:
                result = annotate_transport(result, payload["request_id"], "watchtower_transport",
                                            (time.monotonic() - started) * 1000)
        return result
