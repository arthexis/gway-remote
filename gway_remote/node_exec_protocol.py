"""Narrow JSON-over-stdin node protocol for a future SSH forced command.

Not installed in authorized_keys and not reachable through MCP. Must run under
the existing locked-down gway-exec identity, via an explicitly reviewed
forced-command setup; never execute arbitrary SSH_ORIGINAL_COMMAND.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time

from .node_exec_identity import require_account
from .node_exec_internal_wire import COORDINATION_OPS, OWNER_FIELDS, OWNER_OPS
from .node_exec_contract import (ABB_DEPLOYMENT_OPERATIONS, ABB_PROVIDER_READ_OPERATIONS, RELAY_ONLY_NODE,
                                 abb_provider_catalog_allowed, abb_ocpp_registration, abb_drive_registration,
                                 validate_abb_relay_request, validate_command,
                                 validate_request_id, PROFILE_PROTOCOL_VERSION,
                                 experimental_runtime_seconds, DEFAULT_MEMORY_BYTES, MEMORY_PROFILE_VERSION,
                                 profile_memory_bytes, validate_profile_memory, PROFILE_SLOT_COSTS)

MAX_REQUEST_BYTES = 65536
OPERATIONS = {
    "periodic_health_submit": frozenset({"operation", "node", "request_id"}),
    "periodic_health_result": frozenset({"operation", "node", "request_id"}),
    "probe_provision_status": frozenset({"operation","node","request_id"}),
    "probe_renewal_status": frozenset({"operation","node","request_id"}),
    "probe_provision_install": frozenset({"operation","node","request_id","credential"}),
    "probe_provision_replace": frozenset({"operation","node","request_id","credential","expected_parent"}),
    "observer_provision_status": frozenset({"operation","node","request_id"}),
    "observer_provision_install": frozenset({"operation","node","request_id","credential"}),
    "feed_provision_status": frozenset({"operation","node","request_id"}),
    "feed_provision_install": frozenset({"operation","node","request_id","principal","credential"}),
    "lcd_sound_event": frozenset({"operation", "node", "request_id", "event"}),
    "submit": frozenset({"operation", "node", "request_id", "command"}),
    "power_summary": frozenset({"operation", "node", "request_id"}),
    "runtime_profiles": frozenset({"operation", "node", "request_id"}),
    "submit_profile": frozenset({"operation", "node", "request_id", "command", "profile", "runtime_seconds", "profile_version"}),
    "result_profile": frozenset({"operation", "node", "request_id", "cursor", "runtime_seconds", "profile_version"}),
    "cancel_profile": frozenset({"operation", "node", "request_id", "runtime_seconds", "profile_version"}),
    "health_probe_submit": frozenset({"operation", "node", "request_id"}),
    "health_probe_result": frozenset({"operation", "node", "request_id"}),
    "result": frozenset({"operation", "node", "request_id", "cursor"}),
    "cancel": frozenset({"operation", "node", "request_id"}),
    "limits": frozenset({"operation", "node", "request_id"}),
    "file_upload": frozenset({"operation", "node", "request_id", "key", "upload"}),
    "file_read": frozenset({"operation", "node", "request_id", "filename", "offset"}),
    "workspace_inspect": frozenset({"operation", "node", "request_id", "repository"}),
    "deployment_discovery": frozenset({"operation", "node", "request_id"}),
    "deployment_preview": frozenset({"operation", "node", "request_id", "application"}),
    "deployment_status": frozenset({"operation", "node", "request_id", "application"}),
    "deployment_run": frozenset({"operation", "node", "request_id", "application", "expected_revision"}),
    "provider_list": frozenset({"operation", "node", "request_id"}),
    "provider_select": frozenset({"operation", "node", "request_id", "providers"}),
    "provider_select_tool": frozenset({"operation", "node", "request_id", "providers", "tool"}),
    # Operation-bound read contract: no forwarded OAuth token or scope. The
    # owning node checks the current tool declaration before dispatch.
    "provider_read": frozenset({"operation", "node", "request_id", "provider", "tool", "arguments"}),
    "provider_call": frozenset({"operation", "node", "request_id", "provider", "tool", "arguments"}),
}


OPERATIONS.update({op: frozenset(OWNER_FIELDS) for op in OWNER_OPS})
OPERATIONS.update(COORDINATION_OPS)

def _provider_relay_receipt(request_id, operation, phase, *, started, error=None):
    import syslog

    row = {"request_id": request_id, "operation": operation, "phase": phase}
    if phase != "received":
        row["elapsed_ms"] = (time.monotonic_ns() - started) // 1_000_000
    if error is not None:
        row["category"] = error.code if error.code in (
            "provider_timeout", "provider_unavailable", "permission_denied",
            "tool_declaration_changed", "invalid_provider", "provider_not_registered",
        ) else "provider_error"
        if error.stage in ("initialize", "catalog", "call"):
            row["provider_phase"] = error.stage
    priority = syslog.LOG_WARNING if row.get("category") == "provider_timeout" else syslog.LOG_INFO
    try:
        syslog.syslog(priority, "gway_provider_relay " + json.dumps(row, separators=(",", ":")))
    except OSError:
        pass


def serve_one(raw, *, jobs=None, hostname=None, trusted_relay=False):
    """One message per process, no interactive shell or arbitrary Python calls."""
    protocol_started = time.monotonic_ns()
    require_account()
    if type(raw) is not bytes or len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("oversized request")
    try:
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("invalid request JSON") from None
    if type(req) is not dict or req.get("operation") not in OPERATIONS:
        raise ValueError("invalid operation")
    op = req["operation"]
    fields = set(req)
    expected = OPERATIONS[op]
    if op in ("submit_profile", "result_profile", "cancel_profile") and req.get("profile_version") == MEMORY_PROFILE_VERSION:
        expected = expected | {"memory_max_bytes"}
    if fields != expected:
        raise ValueError("invalid request fields")
    host = hostname if hostname is not None else socket.gethostname()
    if (not re.fullmatch(r"gway-[0-9]+", host) and host != RELAY_ONLY_NODE) or req["node"] != host:
        raise PermissionError("unapproved node")
    if host == RELAY_ONLY_NODE:
        validate_abb_relay_request(req)
        if op in (ABB_PROVIDER_READ_OPERATIONS | ABB_DEPLOYMENT_OPERATIONS) and trusted_relay is not True:
            raise PermissionError("ABB provider read requires trusted relay")
    rid = validate_request_id(req["request_id"])
    if op == "power_summary":
        if host != "gway-001" or trusted_relay is not True:
            raise PermissionError("power summary requires pinned canary relay")
        from .power_monitor import read_snapshot
        return {"node": host, "request_id": rid, "summary": read_snapshot()}
    if op in ("submit", "result", "cancel", "submit_profile", "result_profile", "cancel_profile"):
        from .periodic_health_contract import slot_for
        if slot_for(host, rid) is not None:
            raise PermissionError("periodic probe identity reserved")
    if op in ('probe_provision_status','probe_renewal_status','probe_provision_install','probe_provision_replace','observer_provision_status','observer_provision_install'):
        from .node_exec_identity import selected_user
        if host!='gway-001' or selected_user()!='arthe':raise PermissionError('probe provision target or owner denied')
        from .probe_provision_node import deliver
        result=deliver(op,req.get('credential'),req.get('expected_parent'))
        return {'node':host,'request_id':rid,'result':result}
    if op in ("feed_provision_status", "feed_provision_install"):
        from .activity_feed_provision_node import status, install
        result = status(host) if op == "feed_provision_status" else install(host, req["principal"], req["credential"])
        return {"node": host, "request_id": rid, "result": result}
    if op == "lcd_sound_event":
        from .lcd_sound_event import receive
        from .node_exec_identity import executor_path, selected_user
        event = req["event"]
        if type(event) is not dict or event.get("request_id") != rid:
            raise ValueError("event request mismatch")
        result = receive(event, trusted_node=host,
                         command_path=executor_path(selected_user()))
        return {"node": host, "request_id": rid, "result": result}
    if op == "file_upload":
        upload = req["upload"]
        if (trusted_relay is not True or type(upload) is not dict
                or upload.get("node") != host or upload.get("request_id") != rid):
            raise PermissionError("untrusted upload")
        from .node_file_upload import receive
        return receive(upload, req["key"])
    if op == "file_read":
        # Preserve the operator executor identity for all existing operations.
        # Only the exact, sudoers-pinned reader crosses into gway-exec.
        if host != "gway-001":
            raise PermissionError("file export not provisioned for node")
        payload = json.dumps({"node": host, "request_id": rid,
                              "filename": req["filename"], "offset": req["offset"]},
                             separators=(",", ":")).encode("utf-8")
        argv = ["/usr/bin/sudo", "-n", "-u", "gway-exec",
                "/usr/bin/env", "PYTHONPATH=/opt/gway-remote",
                "/usr/bin/python3", "-m", "gway_remote.node_file_reader"]
        try:
            completed = subprocess.run(argv, input=payload, capture_output=True,
                                       check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            raise PermissionError("file reader unavailable") from None
        if len(completed.stdout) > 16384:
            raise PermissionError("file reader response too large")
        response = json.loads(completed.stdout)
        if (type(response) is not dict or set(response) != {"node", "request_id", "result"}
                or response["node"] != host or response["request_id"] != rid
                or type(response["result"]) is not dict):
            raise PermissionError("uncorrelated file reader response")
        return response
    if op == "workspace_inspect":
        # Bind to the trusted forced-command hostname; resolve paths solely
        # from the existing node-owned provider and workspace registries.
        from .mcp_workspace_inspect import inspect_authorized
        result = inspect_authorized({"node": host, "repository": req["repository"]},
                                    trusted_node=host)
        return {"node": host, "request_id": rid, "result": result}
    if op == "deployment_discovery":
        from .mcp_deployment_resolver import deployment_catalog
        try:
            if host == RELAY_ONLY_NODE:
                from .abb_deployment_policy import catalog
                result = catalog()
            else:
                result = deployment_catalog()
        except (ValueError, PermissionError, OSError):
            return {"node": host, "request_id": rid, "error": "deployment_declaration_invalid"}
        return {"node": host, "request_id": rid, "result": result}
    if op in ("deployment_preview", "deployment_status", "deployment_run"):
        from .mcp_deployment_broker import preview, request_status, accept
        from .mcp_deployment_resolver import deployment_error_code
        options = {}
        if host == RELAY_ONLY_NODE:
            from .abb_deployment_policy import resolve
            options["resolve"] = resolve
        try:
            if op == "deployment_preview":
                result = preview(req["application"], **options)
            elif op == "deployment_status":
                result = request_status(req["application"], rid, **options)
            else:
                result = accept(req["application"], rid, expected_revision=req["expected_revision"], **options)
        except (ValueError, PermissionError, OSError) as exc:
            return {"node": host, "request_id": rid, "error": deployment_error_code(exc)}
        return {"node": host, "request_id": rid, "result": result}
    if op in COORDINATION_OPS:
        if trusted_relay is not True:
            raise PermissionError("coordination_requires_trusted_relay")
        from .agentops_wire import node_exchange
        return {"node":host,"request_id":rid,"result":node_exchange(host,req)}
    if op in OWNER_OPS:
        if trusted_relay is not True:
            raise PermissionError("owner_rpc_requires_trusted_relay")
        from .mcp_owner_bound_wire import validate, reserve
        from .mcp_installed_providers import discover_installed_providers
        from .mcp_node_providers import NodeProviderError, provider_call
        from .node_exec_contract import (ABB_ARTHEXIS_TRANSIENT_ERRORS, abb_provider_scope_allowed)
        scope = validate(req, host)
        reserve(req)
        registrations = discover_installed_providers()
        if host == RELAY_ONLY_NODE:
            registrations = tuple(r for r in registrations if abb_drive_registration(r))
        reviewed = host == RELAY_ONLY_NODE and abb_provider_scope_allowed(req["provider"], req["tool"], scope, owner_bound=True)
        operation = req["provider"] + "_" + req["tool"]
        if reviewed:
            _provider_relay_receipt(rid, operation, "received", started=protocol_started)
        try:
            result = provider_call(registrations, provider=req["provider"],
                                   tool=req["tool"], arguments=req["arguments"],
                                   authorized_scope=scope, verified_principal=req["principal"])
        except NodeProviderError as exc:
            if reviewed:
                _provider_relay_receipt(rid, operation, "failed", started=protocol_started, error=exc)
                if exc.code in ABB_ARTHEXIS_TRANSIENT_ERRORS and exc.provider == req["provider"]:
                    # Dispatch may already have happened. Return a correlated
                    # failure, not a retry directive or proof of no effects.
                    return {"node": host, "request_id": rid, "error": exc.code}
            raise
        if reviewed:
            _provider_relay_receipt(rid, operation, "returned", started=protocol_started)
        return {"node": host, "request_id": rid, "result": result}
    if op in ("provider_list", "provider_select", "provider_select_tool", "provider_call", "provider_read"):
        from .mcp_node_providers import NodeProviderError, dispatch_node_provider_request
        from .mcp_installed_providers import discover_installed_providers
        from .mcp_provider_deadlines import ssh_read_deadline

        deadline = (ssh_read_deadline(req["provider"], req["tool"])
                    if trusted_relay is True and op in ("provider_read", "provider_call") else None)
        if deadline is not None:
            operation = req["provider"] + "_" + req["tool"]
            _provider_relay_receipt(rid, operation, "received", started=protocol_started)
        registry_started = time.monotonic_ns()
        registrations = discover_installed_providers()
        registry_ms = (time.monotonic_ns() - registry_started) // 1_000_000
        if host == RELAY_ONLY_NODE:
            # Only installed read-only OCPP or owner-bound Arthexis discovery.
            # Drive invocation exclusively uses the owner RPC branch above.
            registrations = tuple(r for r in registrations if abb_ocpp_registration(r) or
                                  (op == "provider_list" and abb_drive_registration(r)))
        if op == "provider_list":
            request, scope = {"operation": "provider_list"}, "read"
        elif op == "provider_select":
            request, scope = {"operation": "provider_select", "providers": req["providers"]}, "read"
        elif op == "provider_select_tool":
            request, scope = {key: req[key] for key in ("operation", "providers", "tool")}, "read"
        elif op == "provider_read":
            # Stage B/P3: the verb itself requests only a read operation;
            # validate the LIVE declaration on the node. This is operation
            # semantics, not a second check of the bearer identity.
            scope = "read"
            request = {key: req[key] for key in ("provider", "tool", "arguments")}
            request["operation"] = "provider_call"
        else:
            # The authenticated SSH verb, never a caller-supplied field,
            # chooses execution semantics. Reads use provider_read.
            scope = "execute"
            request = {key: req[key] for key in ("provider", "tool", "arguments")}
            request["operation"] = "provider_call"
        options = {"node_id": host, "trusted_scope": scope}
        if deadline is not None:
            options["ssh_deadline"] = deadline
        android_call = request.get("provider") == "android"
        started = time.monotonic_ns()
        if ((trusted_relay is True and op == "provider_call")
                or android_call or request.get("provider") == "agentops"):
            options["invocation_id"] = rid
        from . import android_path_timing as timing
        android_timing = agentops_timing = None
        if timing.targeted(host, request.get("provider"), request.get("tool"), request.get("arguments")):
            with timing.collect() as android_timing:
                result = dispatch_node_provider_request(registrations, request, **options)
                timing.record("node_dispatch_ms", timing.elapsed(started))
        elif timing.agentops_status_targeted(host, op, request.get("provider"),
                                             request.get("tool"), request.get("arguments")):
            with timing.collect() as agentops_timing:
                result = dispatch_node_provider_request(registrations, request, **options)
                timing.record("node_registry_ms", registry_ms)
                timing.record("node_protocol_ms", timing.elapsed(protocol_started))
        else:
            try:
                result = dispatch_node_provider_request(registrations, request, **options)
            except NodeProviderError as exc:
                if deadline is not None:
                    _provider_relay_receipt(rid, operation, "failed",
                                            started=protocol_started, error=exc)
                    if exc.code == "provider_timeout":
                        return {"node": host, "request_id": rid, "error": "provider_timeout"}
                # A known failure on an authenticated read has no write
                # outcome to reconcile. Return a node/request-bound safe
                # code rather than an indistinguishable nonzero SSH exit.
                if (trusted_relay is True and op == "provider_read"
                        and exc.code in ("provider_unavailable", "provider_timeout")):
                    return {"node": host, "request_id": rid, "error": exc.code}
                raise
            if deadline is not None:
                _provider_relay_receipt(rid, operation, "returned", started=protocol_started)
        if host == RELAY_ONLY_NODE and op == "provider_list":
            if not all(abb_provider_catalog_allowed(p) for p in result["providers"]):
                raise PermissionError("ABB provider catalog denied")
            for provider in result["providers"]:
                # The generic discovery helper also advertises optimizations
                # that the restricted ABB wire explicitly does not accept.
                provider.pop("supports_provider_select", None)
                provider.pop("supports_provider_select_tool", None)
        if android_call and request.get("tool") == "scenario_run":
            from .android_invocation_trace import annotate_transport
            result = annotate_transport(result, rid, "node_transport",
                                        timing.elapsed(started))
        envelope = {"node": host, "request_id": rid, "result": result}
        if android_timing:
            envelope["android_timing"] = android_timing
        if agentops_timing and set(agentops_timing) == timing.STATUS_FIELDS:
            envelope["agentops_status_timing"] = agentops_timing
        return envelope
    if op == "limits":
        from .node_exec_worker import configured_max_active

        return {"node": host, "request_id": rid,
                "concurrent_jobs_per_node": configured_max_active()}
    if op == "runtime_profiles":
        from .node_exec_profile_policy import allowed_profiles
        from .node_exec_worker import configured_max_active, profile_memory_capacity, memory_delegated
        capacity = configured_max_active()
        delegated = memory_delegated()
        profiles = {p: seconds for p, seconds in allowed_profiles(host).items()
                    if delegated and PROFILE_SLOT_COSTS[p] <= capacity}
        memory_capacity = profile_memory_capacity() if delegated else 0
        return {"node": host, "request_id": rid, "profile_version": PROFILE_PROTOCOL_VERSION,
                "profiles": profiles, "concurrent_jobs_per_node": capacity,
                "memory_profile_version": MEMORY_PROFILE_VERSION,
                "profile_slot_costs": dict(PROFILE_SLOT_COSTS),
                "slot_capacity": capacity,
                "memory_capacity_bytes": memory_capacity,
                "profile_memory_bytes": {p: profile_memory_bytes(p) for p in profiles
                                         if profile_memory_bytes(p) + (DEFAULT_MEMORY_BYTES if PROFILE_SLOT_COSTS[p] < capacity else 0) <= memory_capacity}}
    if jobs is None:
        from .node_exec_worker import Jobs

        jobs = Jobs()
    if op in ("submit_profile", "result_profile", "cancel_profile"):
        if (type(req["profile_version"]) is not int or req["profile_version"] not in (PROFILE_PROTOCOL_VERSION, MEMORY_PROFILE_VERSION)
                or type(req["runtime_seconds"]) is not int or req["runtime_seconds"] not in (300, 900)):
            raise ValueError("invalid negotiated profile")
        budget = req["runtime_seconds"]
        memory = req.get("memory_max_bytes", DEFAULT_MEMORY_BYTES)
        validate_profile_memory(budget, memory)
        if req["profile_version"] == MEMORY_PROFILE_VERSION and memory == DEFAULT_MEMORY_BYTES:
            raise ValueError("memory profile requires enlarged budget")
        envelope = {"node": host, "request_id": rid,
                    "profile_version": req["profile_version"], "runtime_seconds": budget}
        if req["profile_version"] == MEMORY_PROFILE_VERSION:
            envelope["memory_max_bytes"] = memory
        if op == "submit_profile":
            from .node_exec_profile_policy import allowed_profiles
            profile = req["profile"]
            if experimental_runtime_seconds(profile) != budget:
                raise ValueError("profile budget mismatch")
            if allowed_profiles(host).get(profile) != budget:
                raise PermissionError("node runtime profile not enabled")
            validate_command(host, req["command"])
            try:
                jobs.submit(host, req["command"], request_id=rid, experimental_profile=profile,
                            **({"memory_max_bytes": memory} if req["profile_version"] == MEMORY_PROFILE_VERSION else {}))
            except RuntimeError as exc:
                # Only these pre-admission failures are conclusive; other
                # failures can follow reservation or an uncertain launch.
                if str(exc) in ("experimental runtime capacity exhausted", "executor busy",
                                "executor admission closed"):
                    return {**envelope, "status": "rejected", "reason": "capacity_or_admission"}
                raise
            return {**envelope, "status": "accepted"}
        # Revocation prevents NEW work, not safe receipt recovery/cancellation.
        if jobs.runtime_profile_binding(rid) != budget or jobs.runtime_memory_binding(rid) != memory:
            raise PermissionError("runtime profile receipt binding mismatch")
        if op == "result_profile":
            result = jobs.result(rid, req["cursor"])
            if result["node"] != host:
                raise PermissionError("job belongs to another node")
            return {**result, **envelope}
        if jobs.row(rid)["node"] != host:
            raise PermissionError("job belongs to another node")
        return {**envelope, "status": jobs.cancel(rid)}
    if op in ('periodic_health_submit', 'periodic_health_result'):
        from .periodic_health_contract import COMMAND, validate_probe
        slot = validate_probe(host, rid, submit=op == 'periodic_health_submit')
        if op == 'periodic_health_submit':
            # Reuse the already authenticated five-minute maintenance cadence.
            # Only gway-001's existing private desktop spool is eligible.
            if host == "gway-001" and trusted_relay is True:
                from .desktop_artifact import maintain_spool
                maintain_spool()
            try:
                jobs.submit(host, COMMAND, request_id=rid, periodic_slot=slot)
            except RuntimeError as exc:
                if str(exc) == 'executor busy':
                    return {'node':host,'request_id':rid,'status':'busy'}
                if str(exc) == 'executor user manager unavailable':
                    return {'node':host,'request_id':rid,'status':'failed'}
                raise
            return {'node':host,'request_id':rid,'status':'accepted'}
        return jobs.periodic_result(host, rid)
    if op in ('health_probe_submit', 'health_probe_result'):
        from .mcp_health_probe_contract import NODE, nonce_command, project_result
        if host != NODE:
            raise PermissionError('probe_node_denied')
        command = nonce_command(rid)
        if op == 'health_probe_submit':
            from .node_exec_worker import ExecutorBusy
            try:
                jobs.submit(host, command, request_id=rid,health_probe=True)
            except ExecutorBusy:
                return {'node': host, 'request_id': rid, 'status': 'busy'}
            except RuntimeError as exc:
                if str(exc) == 'executor user manager unavailable':
                    return {'node':host,'request_id':rid,'status':'rejected','failure_stage':'worker_readiness'}
                raise
            return {'node':host,'request_id':rid,'status':'accepted'}
        return jobs.probe_result(rid)
    if op == "submit":
        from .node_exec_worker import ExecutorBusy
        validate_command(host, req["command"])
        try:
            jobs.submit(host, req["command"], request_id=rid)
        except ExecutorBusy:
            return {"node": host, "request_id": rid, "status": "rejected",
                    "reason": "capacity_exhausted"}
        except RuntimeError as exc:
            # Only an exact, locally proven worker-readiness condition is typed.
            # Never send exception text, commands or host configuration.
            if str(exc) == "executor user manager unavailable":
                return {"node": host, "request_id": rid, "status": "rejected",
                        "failure_stage": "worker_readiness"}
            raise
        return {"node": host, "request_id": rid, "status": "accepted"}
    if op == "result":
        cursor = req["cursor"]
        if type(cursor) is not int or cursor < 0:
            raise ValueError("invalid cursor")
        result = jobs.result(rid, cursor)
        if result["node"] != host:
            raise PermissionError("job belongs to another node")
        return result
    row = jobs.row(rid)
    if row["node"] != host:
        raise PermissionError("job belongs to another node")
    return {"node":host, "request_id":rid, "status":jobs.cancel(rid)}


def _write_protocol_reply(raw, result, *, trusted_relay, started):
    # Only a successfully validated serve_one reply can reach this boundary.
    # The reviewed operation name comes from the same narrow deadline table.
    from .mcp_provider_delivery import reviewed_operation

    operation = reviewed_operation(json.loads(raw)) if trusted_relay else None
    if operation is None:
        print(json.dumps(result, separators=(",", ":")))
        return 0
    rid = result["request_id"]
    try:
        encoded = json.dumps(result, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        _provider_relay_receipt(rid, operation, "reply_encode_failed", started=started)
        return 1
    try:
        print(encoded, flush=True)
    except (OSError, ValueError):
        _provider_relay_receipt(rid, operation, "reply_write_failed", started=started)
        return 1
    # Flush proves only local delivery to stdout, not gateway or HTTP delivery.
    _provider_relay_receipt(rid, operation, "reply_flushed", started=started)
    return 0


def main():
    # SSH dispatch is not enabled by installing this module. When connected to
    # SSH, the operator must independently bind a fixed, dedicated key to this
    # module and restrict forwarding, PTY and environment.
    try:
        # sudo sets this for the fixed gway-relay transition. This is not
        # an isolation mechanism against the trusted local installation user.
        import pwd
        try:
            relay = pwd.getpwnam("gway-relay")
            trusted = (os.environ.get("SUDO_USER") == relay.pw_name
                       and os.environ.get("SUDO_UID") == str(relay.pw_uid))
        except KeyError:
            trusted = False
        # This process entry point is exclusively the installed ForceCommand.
        # Fail on a missing transition before consuming input. SSH and sudoers
        # enforce provenance; serve_one independently requires the selected UID.
        if not trusted or os.getuid() != os.geteuid() or os.geteuid() == 0:
            raise PermissionError("invalid relay transition")
        started = time.monotonic_ns()
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        result = serve_one(raw, trusted_relay=trusted)
        return _write_protocol_reply(raw, result, trusted_relay=trusted, started=started)
    except (ValueError, PermissionError, RuntimeError, OSError):
        # Never return raw command, stderr secrets, filesystem paths or tokens.
        print(json.dumps({"error":"node operation rejected"}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
