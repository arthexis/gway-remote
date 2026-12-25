"""Scoped execution authorization, identity checks and crash-safe deduplication."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import sqlite3
import subprocess
import time

from .node_exec_contract import (validate_command, PROFILE_PROTOCOL_VERSION,
    experimental_runtime_seconds, RELAY_ONLY_NODE, PROFILE_START_WORK_SECONDS, PROFILE_RPC_SECONDS,
    MEMORY_PROFILE_VERSION, DEFAULT_MEMORY_BYTES, MAX_PROFILE_MEMORY_CAPACITY, profile_memory_bytes, profile_wire_fields, PROFILE_SLOT_COSTS)
from .node_exec_worker import validate_request_id
from .watchtower_exec_transport import RequestLedger, DormantRelay, HEX_SHA256, pinned_transport
from . import node_registry_inventory
from .watchtower_exec_failure_receipts import FailureReceipts, ProfileNegotiationError

_KEY_ID = re.compile(r"[0-9a-f]{24}")


def _now():
    return datetime.now(timezone.utc)


class AuthorizedExecution:
    """Execute-scoped authorization with current enrollment checks and durable deduplication."""

    def __init__(self, ledger, approvals, relay, *, enabled=False):
        self.ledger = ledger
        self.relay = relay
        self.enabled = enabled

    def _allow(self, principal):
        if not self.enabled or not self.relay.enabled:
            raise PermissionError("remote execution disabled")
        if type(principal) is not str or not _KEY_ID.fullmatch(principal):
            raise PermissionError("invalid execute principal")

    def _current_eligibility(self, node):
        """Fail closed against the root-published current enrollment projection."""
        pinned = pinned_transport(self.relay.transport, node).node
        inventory = node_registry_inventory.load()
        rows = [r for r in inventory["nodes"] if r["node"] == node]
        if (len(rows) != 1 or node != pinned.node or
                rows[0]["registered"] is not True or
                rows[0]["identity_verified"] is not True or
                rows[0]["execute_eligible"] is not True or
                rows[0]["reachable"] != "reachable" or
                rows[0]["address"] != pinned.wireguard_address):
            raise PermissionError("current enrolled execution eligibility denied")

    def _check_start_eligibility(self, node, request_id, principal):
        try:
            self._current_eligibility(node)
        except PermissionError:
            # Record the failed check at its origin, before the signed bridge
            # can collapse the error. This is not a claim about SSH or dispatch.
            FailureReceipts(self.ledger).record(request_id, principal, "current_eligibility")
            raise

    def _negotiate_profile(self, node, choices, deadline):
        from .node_exec_profile_policy import allowed_profiles
        policy = {} if node == RELAY_ONLY_NODE else allowed_profiles(node)
        candidates = [name for name in choices
                      if policy.get(name) == experimental_runtime_seconds(name)]
        if not candidates:
            raise ProfileNegotiationError("gateway_profile_not_enabled")
        rid = secrets.token_hex(16)
        # One reconnect for a read-only capability refresh, sharing the original budget.
        for attempt in range(2):
            if time.monotonic() >= deadline:
                raise ProfileNegotiationError("profile_capability_unavailable")
            try:
                reply = self.relay.transport.invoke({"operation":"runtime_profiles", "node":node, "request_id":rid},
                                                    deadline=deadline)
                break
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                transient = (isinstance(exc, (ConnectionError, TimeoutError, subprocess.TimeoutExpired))
                             or isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 255)
                if attempt or not transient:
                    raise ProfileNegotiationError("profile_capability_unavailable") from None
        if (type(reply) is not dict or reply.get("node") != node or reply.get("request_id") != rid
                or type(reply.get("profile_version")) is not int
                or reply["profile_version"] != PROFILE_PROTOCOL_VERSION
                or type(reply.get("profiles")) is not dict
                or type(reply.get("concurrent_jobs_per_node")) is not int
                or not 1 <= reply["concurrent_jobs_per_node"] <= 8):
            raise ProfileNegotiationError("profile_capability_invalid")
        # Only absence from a valid capability map permits a larger choice.
        # Never retry a rejected submit or reinterpret a malformed budget.
        profile = next((name for name in candidates if name in reply["profiles"]), None)
        if profile is None:
            denials = reply.get("profile_denials")
            details = [denials.get(name) for name in candidates] if type(denials) is dict else []
            safe = {"node_profile_not_enabled", "memory_controller_unavailable",
                    "profile_slot_capacity", "profile_memory_capacity"}
            if details and all(type(detail) is str and detail in safe and detail == details[0] for detail in details):
                raise ProfileNegotiationError(details[0])
            raise ProfileNegotiationError("node_profile_unavailable")
        if (type(reply["profiles"][profile]) is not int
                or reply["profiles"][profile] != experimental_runtime_seconds(profile)):
            raise ProfileNegotiationError("profile_capability_invalid")
        memory = profile_memory_bytes(profile)
        capacity = reply["concurrent_jobs_per_node"]
        if (type(reply.get("slot_capacity")) is not int
                or reply["slot_capacity"] != capacity
                or reply.get("profile_slot_costs") != PROFILE_SLOT_COSTS
                or any(type(v) is not int for v in reply["profile_slot_costs"].values())):
            raise ProfileNegotiationError("profile_capability_invalid")
        if PROFILE_SLOT_COSTS[profile] > capacity:
            raise ProfileNegotiationError("profile_slot_capacity")
        headroom = DEFAULT_MEMORY_BYTES if PROFILE_SLOT_COSTS[profile] < capacity else 0
        if (type(reply.get("memory_profile_version")) is not int
                or reply["memory_profile_version"] != MEMORY_PROFILE_VERSION
                or type(reply.get("profile_memory_bytes")) is not dict
                or type(reply.get("memory_capacity_bytes")) is not int
                or not 0 <= reply["memory_capacity_bytes"] <= MAX_PROFILE_MEMORY_CAPACITY):
            raise ProfileNegotiationError("profile_capability_invalid")
        if memory + headroom > reply["memory_capacity_bytes"]:
            raise ProfileNegotiationError("profile_memory_capacity")
        if (type(reply["profile_memory_bytes"].get(profile)) is not int
                or reply["profile_memory_bytes"][profile] != memory):
            raise ProfileNegotiationError("profile_capability_invalid")
        return profile, memory

    def _bound_digest(self, request_id, node, command, principal, host_key, profile):
        from .watchtower_exec_transport import _digest
        binding = self.ledger.profile_binding(request_id)
        if (binding["profile"] if binding else None) != profile:
            raise PermissionError("request ID already bound to another job")
        return _digest(node, command, principal, host_key, profile,
                       binding.get("memory_max_bytes") if binding else None)

    def _execution_start_receipt(self, request_id, node, status, profile):
        response = {"request_id":request_id, "node":node, "status":status}
        if profile is not None:
            binding = self.ledger.profile_binding(request_id)
            response.update(profile=profile, **profile_wire_fields(binding))
        if profile is not None or status == "failed":
            reason = self.ledger.profile_rejection(request_id)
            if reason is not None:
                response["reason"] = reason
                detail = self.ledger.profile_rejection_detail(request_id)
                if detail is not None:
                    response["admission_detail"] = detail
        return response

    def exec(self, *, principal, request_id, node, command, wait_seconds=10, profile=None,
             _profile_deadline=None, min_runtime_seconds=None, min_memory_mib=None):
        if type(wait_seconds) is not int or not 0 <= wait_seconds <= 10:
            raise ValueError("invalid inline wait")
        self._allow(principal)
        validate_request_id(request_id)
        validate_command(node, command)
        # Reserve room for a full result RPC within the gateway response budget.
        inline_cutoff = time.monotonic() + PROFILE_START_WORK_SECONDS - PROFILE_RPC_SECONDS
        automatic = profile == "auto"
        if automatic:
            from .node_exec_contract import auto_candidates
            choices = auto_candidates(min_runtime_seconds, min_memory_mib)
            profile = choices[0]
            wait_seconds = 0
        else:
            if min_runtime_seconds is not None or min_memory_mib is not None:
                raise ValueError("resource minima require profile auto")
            choices = (profile,)
        deadline = _profile_deadline if automatic else None
        if profile is not None:
            experimental_runtime_seconds(profile)
            deadline = time.monotonic() + PROFILE_START_WORK_SECONDS
            if _profile_deadline is not None:
                deadline = min(deadline, _profile_deadline)
        self._check_start_eligibility(node, request_id, principal)
        # First insertion wins. Retrying an already known request ID never
        # redispatches, even when its status is uncertain or the process restarted.
        from datetime import timedelta
        try:
            prior = self.ledger.get(request_id)
        except ValueError as exc:
            if str(exc) != "request not found":
                raise
            prior = None
        if prior is not None:
            if automatic and profile is not None:
                binding = self.ledger.profile_binding(request_id)
                if (not binding or binding["profile"] not in choices
                        or binding.get("memory_max_bytes", DEFAULT_MEMORY_BYTES) < min_memory_mib * 2**20):
                    raise PermissionError("request ID already bound to another job")
                profile = binding["profile"]
            if (prior["node"] != node or prior["principal"] != principal or
                    prior["host_key_sha256"] != pinned_transport(self.relay.transport, node).node.host_key_sha256 or
                    prior["command_sha256"] != self._bound_digest(request_id, node, command, principal,
                        pinned_transport(self.relay.transport, node).node.host_key_sha256, profile)):
                raise PermissionError("request ID already bound to another job")
            if profile is not None and prior["state"] == "reserved":
                self.ledger.expire_profile_reservation(request_id)
                prior = self.ledger.get(request_id)
            return self._execution_start_receipt(request_id, node, prior["state"], profile)
        memory = None
        if profile is not None:
            # Do not negotiate/retry an existing ID. An old node must fail
            # before a new reservation, never fall back to a v1 submit.
            try:
                profile, memory = self._negotiate_profile(node, choices, deadline)
                if time.monotonic() >= deadline:
                    raise ProfileNegotiationError("profile_capability_unavailable")
            except ProfileNegotiationError as exc:
                FailureReceipts(self.ledger).record(request_id, principal, exc.stage, "blocked")
                raise
        # Persist the original dispatch window for restart recovery.
        remaining = 120 if deadline is None else min(120, deadline-time.monotonic())
        if remaining <= 0:
            raise TimeoutError("profile negotiation deadline exhausted")
        expiry = (_now() + timedelta(seconds=remaining)).isoformat()
        try:
            self.ledger.reserve(request_id=request_id, node=node, command=command,
                                principal=principal,
                                host_key_sha256=pinned_transport(self.relay.transport, node).node.host_key_sha256,
                                expires_at=expiry, **({"profile":profile, "memory_max_bytes":memory} if profile is not None else {}))
        except ValueError:
            # Another request with this ID may have won the atomic reservation.
            # Re-read and prove exact identity before returning; never redispatch.
            existing = self.ledger.get(request_id)
            if (existing["node"] != node or existing["principal"] != principal
                    or existing["host_key_sha256"] != pinned_transport(self.relay.transport, node).node.host_key_sha256
                    or existing["command_sha256"] != self._bound_digest(request_id, node, command, principal,
                        pinned_transport(self.relay.transport, node).node.host_key_sha256, profile)):
                raise PermissionError("request ID already bound to another job")
            if profile is not None and existing["state"] == "reserved":
                self.ledger.expire_profile_reservation(request_id)
                existing = self.ledger.get(request_id)
            return self._execution_start_receipt(request_id, node, existing["state"], profile)
        self._check_start_eligibility(node, request_id, principal)
        if profile is not None:
            from .node_exec_profile_policy import allowed_profiles
            if allowed_profiles(node).get(profile) != experimental_runtime_seconds(profile):
                raise PermissionError("gateway runtime profile revoked")
        if automatic and profile is None and deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("automatic start deadline exhausted")
        dispatched = self.relay.dispatch(request_id, **(
            {"deadline":deadline} if profile is not None and deadline is not None else {}))
        evidence = dispatched if type(dispatched) is dict else {}
        status = evidence.get("status") if evidence else dispatched
        response = {"request_id": request_id, "node": node, "status": status}
        if status == "uncertain" and evidence.get("failure_stage") in (
                "ssh_transport", "worker_readiness"):
            response["failure_stage"] = evidence["failure_stage"]
            FailureReceipts(self.ledger).record(request_id, principal, evidence["failure_stage"])
        if profile is not None:
            # Profile calls are always asynchronous: negotiation and dispatch
            # have separate bounded RPCs; no inline result RPC is started.
            return self._execution_start_receipt(request_id, node, status, profile) | (
                {"failure_stage":response["failure_stage"]} if "failure_stage" in response else {}) | (
                {"reason":evidence["reason"]} if evidence.get("reason") == "dispatch_deadline_exhausted" else {})
        if status == "failed" and evidence.get("reason") == "capacity_exhausted":
            response["reason"] = evidence["reason"]
        if status != "dispatched" or wait_seconds == 0:
            return response
        deadline = min(inline_cutoff, time.monotonic() + wait_seconds)
        while time.monotonic() < deadline:
            result = self.relay.result(request_id)
            if result.get("status") in {"succeeded", "failed", "cancelled", "timed_out"}:
                return result
            if result.get("result_available") is False or "status" not in result:
                return response
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return response
            time.sleep(min(0.2, remaining))
        return response

    def deployment_preview(self, *, node, application, revision="main"):
        """Read-only pinned preview with sanitized stage-specific failures."""
        from .mcp_deployment_resolver import normalize_application
        from .watchtower_exec_transport import SSHTransportFailure
        application = normalize_application(application)
        if node == RELAY_ONLY_NODE:
            from .node_exec_contract import validate_abb_deployment_application
            validate_abb_deployment_application(application)
        if type(node) is not str or revision != "main":
            raise ValueError("unsupported deployment revision or target")
        try:
            self._allow_preview_eligibility(node)
        except (PermissionError, ValueError, OSError):
            if not self.enabled or not self.relay.enabled:
                raise PermissionError("deployment_execution_disabled") from None
            raise PermissionError("deployment_inventory_binding_denied") from None
        try:
            pinned = pinned_transport(self.relay.transport, node)
        except (PermissionError, ValueError, AttributeError):
            raise PermissionError("deployment_pinned_transport_unavailable") from None
        import secrets
        request_id = secrets.token_hex(16)
        try:
            response = pinned.invoke({
                "operation": "deployment_preview", "node": node,
                "request_id": request_id, "application": application})
        except PermissionError:
            raise PermissionError("deployment_permission_denied") from None
        except (SSHTransportFailure, OSError, subprocess.SubprocessError):
            raise PermissionError("deployment_ssh_unverified") from None
        except (ValueError, KeyError, TypeError):
            raise PermissionError("deployment_node_protocol_unavailable") from None
        if (type(response) is dict and response.get("node") == node and
                response.get("request_id") == request_id and response.get("error") in {
                    "deployment_invalid_application", "deployment_unknown_application",
                    "deployment_not_enabled", "deployment_no_declaration",
                    "deployment_declaration_invalid", "deployment_permission_denied"}):
            raise PermissionError(response["error"])
        if (type(response) is not dict or response.get("node") != node or
                response.get("request_id") != request_id or
                type(response.get("result")) is not dict):
            raise PermissionError("deployment_node_protocol_unavailable")
        result = response["result"]
        if (result.get("application") != application or
                result.get("status") != "declared" or
                type(result.get("revision")) is not str or
                not re.fullmatch(r"[0-9a-f]{40}", result["revision"])):
            raise PermissionError("deployment_declaration_unavailable")
        return {"node": node, "application": application,
                "revision": result["revision"],
                "status": "eligible", "execution": "node-owned-operator",
                "note": "read-only; execution revalidates installed provider"}

    def deployment_discovery(self, *, node):
        """Read the live node-owned declarations over its attested transport."""
        import secrets
        from .mcp_deployment_resolver import _APP, APPLICATION_ALIASES
        from .watchtower_exec_transport import SSHTransportFailure
        try:
            self._allow_preview_eligibility(node)
        except (PermissionError, ValueError, OSError):
            if not self.enabled or not self.relay.enabled:
                raise PermissionError("deployment_execution_disabled") from None
            raise PermissionError("deployment_inventory_binding_denied") from None
        try:
            pinned = pinned_transport(self.relay.transport, node)
        except (PermissionError, ValueError, AttributeError):
            raise PermissionError("deployment_pinned_transport_unavailable") from None
        request_id = secrets.token_hex(16)
        try:
            response = pinned.invoke({"operation": "deployment_discovery", "node": node,
                                      "request_id": request_id})
        except PermissionError:
            raise PermissionError("deployment_permission_denied") from None
        except (SSHTransportFailure, OSError, subprocess.SubprocessError):
            raise PermissionError("deployment_ssh_unverified") from None
        except (ValueError, KeyError, TypeError):
            raise PermissionError("deployment_node_protocol_unavailable") from None
        if (type(response) is dict and response.get("node") == node and
                response.get("request_id") == request_id and
                response.get("error") == "deployment_declaration_invalid"):
            raise PermissionError("deployment_declaration_invalid")
        if (type(response) is not dict or response.get("node") != node or
                response.get("request_id") != request_id or
                type(response.get("result")) is not list or len(response["result"]) > 32):
            raise PermissionError("deployment_node_protocol_unavailable")
        seen = set()
        for row in response["result"]:
            if (type(row) is not dict or set(row) != {"application", "alias", "revision", "status"}
                    or type(row["application"]) is not str or not _APP.fullmatch(row["application"])
                    or row["application"] in seen
                    or row["alias"] != next((a for a, c in APPLICATION_ALIASES.items() if c == row["application"]), None)
                    or row["status"] not in {"declared", "not_enabled", "no_declaration", "declaration_invalid"}
                    or (row["status"] == "declared" and (type(row["revision"]) is not str or not re.fullmatch(r"[0-9a-f]{40}", row["revision"])))
                    or (row["status"] != "declared" and row["revision"] is not None)):
                raise PermissionError("deployment_node_protocol_unavailable")
            if node == RELAY_ONLY_NODE:
                from .node_exec_contract import validate_abb_deployment_application
                validate_abb_deployment_application(row["application"])
            seen.add(row["application"])
        return {"node": node, "applications": response["result"]}

    def _allow_preview_eligibility(self, node):
        if not self.enabled or not self.relay.enabled:
            raise PermissionError("deployment execution is not enabled")
        self._current_eligibility(node)

    def deployment(self, *, principal, request_id, node, application,
                   revision="main", status=False):
        """Deployment status is restricted to its original authenticated request.

        Node receipt evidence is projected only after the principal, transport,
        request ID, application and immutable revision have been checked.
        """
        from .deployment_progress import progress, transport_code, public_receipt
        from .mcp_deployment_resolver import normalize_application, DEPLOYMENT_NODE_ERRORS
        from .watchtower_exec_transport import _digest
        application = normalize_application(application)
        if node == RELAY_ONLY_NODE:
            from .node_exec_contract import validate_abb_deployment_application
            validate_abb_deployment_application(application)
        if type(status) is not bool:
            raise ValueError("invalid deployment status")
        self._allow(principal)
        validate_request_id(request_id)
        if (revision != "main"):
            raise ValueError("unsupported deployment target")
        try:
            self._current_eligibility(node)
        except PermissionError:
            raise PermissionError("deployment_inventory_binding_denied") from None
        if status:
            row = self.ledger.get(request_id)
            binding = row["command"]
            try:
                stored = json.loads(binding.removeprefix("deployment:"))
            except (ValueError, TypeError):
                raise PermissionError("invalid persisted deployment binding")
            if (not binding.startswith("deployment:") or type(stored) is not list
                    or len(stored) != 2 or stored[0] != application
                    or type(stored[1]) is not str
                    or not re.fullmatch(r"[0-9a-f]{40}", stored[1])):
                raise PermissionError("invalid persisted deployment revision")
            pinned = pinned_transport(self.relay.transport, node)
            if (row["node"] != node or row["principal"] != principal
                    or row["host_key_sha256"] != pinned.node.host_key_sha256
                    or row["command"] != binding
                    or row["command_sha256"] != _digest(
                        node, binding, principal, pinned.node.host_key_sha256)):
                raise PermissionError("deployment request binding mismatch")
            def unavailable(code):
                return {"node": node, "request_id": request_id, "application": application,
                        "ledger_state": row["state"], "status": "uncertain", "code": code,
                        "progress": progress(application, stored[1], {}, code=code)}

            try:
                response = pinned.invoke({
                    "operation": "deployment_status", "node": node,
                    "request_id": request_id, "application": application})
            except PermissionError:
                raise PermissionError("deployment_permission_denied") from None
            except (OSError, subprocess.SubprocessError) as exc:
                return unavailable(transport_code(exc))
            if (type(response) is dict and response.get("node") == node
                    and response.get("request_id") == request_id
                    and response.get("error") in DEPLOYMENT_NODE_ERRORS):
                if response["error"] == "deployment_request_not_found":
                    return unavailable(response["error"])
                raise PermissionError(response["error"])
            if (type(response) is not dict or response.get("node") != node or
                    response.get("request_id") != request_id or
                    type(response.get("result")) is not dict):
                raise PermissionError("uncorrelated deployment status")
            receipt = response["result"]
            if (receipt.get("application") != application or
                    receipt.get("request_id") != request_id or
                    receipt.get("revision") != stored[1]):
                raise PermissionError("deployment receipt binding mismatch")
            state = receipt.get("state")
            if state not in {"accepted", "running", "succeeded", "failed", "uncertain"}:
                raise PermissionError("invalid deployment receipt state")
            if state in {"succeeded", "failed"}:
                if row["state"] != state:
                    self.ledger.record_result_state(request_id, state)
                if row["state"] not in {"succeeded", "failed", "cancelled", "timed_out"}:
                    # The node-owned receipt is correlated and durable BEFORE
                    # any LCD/audio side effect. Do not replay on later polls.
                    self._feed_deployment(application, node, request_id, state, stored[1])
                    self._deployment_notice(application, node, request_id, state)
            elif row["state"] in {"succeeded", "failed", "cancelled", "timed_out"}:
                raise PermissionError("node receipt contradicts terminal ledger")
            return {"node": node, "request_id": request_id,
                    "application": application,
                    "ledger_state": state if state in ("succeeded", "failed") else row["state"],
                    "progress": progress(application, stored[1], receipt),
                    "result": public_receipt(receipt)}
        preview = self.deployment_preview(node=node, application=application,
                                          revision=revision)
        pinned = pinned_transport(self.relay.transport, node)
        pinned_revision = preview["revision"]
        if type(pinned_revision) is not str or not re.fullmatch(r"[0-9a-f]{40}", pinned_revision):
            raise PermissionError("invalid pinned deployment revision")
        binding = "deployment:" + json.dumps([application, pinned_revision], separators=(",", ":"))
        digest = _digest(node, binding, principal, pinned.node.host_key_sha256)
        try:
            prior = self.ledger.get(request_id)
        except ValueError as exc:
            if str(exc) != "request not found":
                raise
            prior = None
        if prior is not None:
            if (prior["node"] != node or prior["principal"] != principal
                    or prior["host_key_sha256"] != pinned.node.host_key_sha256
                    or prior["command"] != binding or prior["command_sha256"] != digest):
                raise PermissionError("deployment request ID binding mismatch")
            return {"node": node, "request_id": request_id, "application": application,
                    "status": prior["state"],
                    "progress": progress(application, pinned_revision, {})}
        expiry = (_now() + timedelta(seconds=120)).isoformat()
        try:
            self.ledger.reserve_deployment(
                request_id=request_id, node=node, application=application,
                revision=pinned_revision, principal=principal,
                host_key_sha256=pinned.node.host_key_sha256, expires_at=expiry)
        except (RuntimeError, sqlite3.IntegrityError) as exc:
            code = {"ledger full; fail closed rather than forget IDs": "deployment_capacity",
                    "gateway admission closed": "deployment_busy"}.get(str(exc))
            if not code:
                raise
            raise PermissionError(code) from None
        self._current_eligibility(node)
        if not self.ledger.claim_dispatch(request_id):
            return {"node": node, "request_id": request_id, "application": application,
                    "status": self.ledger.get(request_id)["state"],
                    "progress": progress(application, pinned_revision, {})}
        node_error = None
        try:
            response = pinned.invoke({"operation": "deployment_run", "node": node,
                                      "request_id": request_id, "application": application,
                                      "expected_revision": pinned_revision})
            if (type(response) is dict and response.get("node") == node
                    and response.get("request_id") == request_id
                    and response.get("error") in DEPLOYMENT_NODE_ERRORS):
                node_error = response["error"]
            result = response.get("result") if type(response) is dict else None
            if (type(response) is not dict or response.get("node") != node
                    or response.get("request_id") != request_id
                    or type(result) is not dict or result.get("application") != application
                    or result.get("request_id") != request_id
                    or result.get("revision") != pinned_revision
                    or result.get("state") not in {"accepted", "running", "succeeded", "failed", "uncertain"}):
                raise PermissionError("uncorrelated deployment acknowledgement")
        except (OSError, ValueError, RuntimeError, PermissionError, subprocess.SubprocessError) as exc:
            # The request might have reached the node; never retry the claim.
            self.ledger.mark_dispatched(request_id, confirmed=False)
            self._feed_deployment(application, node, request_id, "uncertain", pinned_revision)
            rejection = ({"state": "rejected", "phase": "preflight", "mutated": False}
                         if node_error in {"deployment_busy", "deployment_declaration_drift",
                                           "deployment_not_enabled", "deployment_no_declaration"} else {})
            return {"node": node, "request_id": request_id, "application": application,
                    "status": "uncertain", **({"code": node_error} if node_error else {}),
                    "progress": progress(application, pinned_revision, rejection,
                                         code=node_error or transport_code(exc))}
        self.ledger.mark_dispatched(request_id, confirmed=True)
        self._feed_deployment(application, node, request_id, "running", pinned_revision)
        if result["state"] in {"succeeded", "failed"}:
            self.ledger.record_result_state(request_id, result["state"])
            self._feed_deployment(application, node, request_id, result["state"], pinned_revision)
            self._deployment_notice(application, node, request_id, result["state"])
        elif result["state"] in {"accepted", "running"}:
            self._deployment_notice(application, node, request_id, "running")
        elif result["state"] == "uncertain":
            self._feed_deployment(application, node, request_id, "uncertain", pinned_revision)
        return {"node": node, "request_id": request_id, "application": application,
                "status": result["state"], "result": public_receipt(result),
                "progress": progress(application, pinned_revision, result)}

    def _feed_deployment(self, application, node, request_id, state, sha):
        try:
            from .activity_feed_hooks import broker, enabled
            if not enabled():
                return
            row = self.ledger.get(request_id)
            event_state = {"running": "started", "succeeded": "activated",
                           "failed": "failed", "uncertain": "uncertain"}[state]
            at = row["created_at"] if state == "running" else row["updated_at"]
            broker(application, node, request_id, event_state, at, sha)
        except Exception:
            pass

    @staticmethod
    def _deployment_notice(application, node, request_id, state):
        """Optional trusted Watchtower notification, never deployment authority."""
        try:
            from .watchtower_deploy_notices import emit
            emit(application, node, request_id, state)
        except Exception:
            # No notification failure may alter a persisted node receipt,
            # repeat a recipe or fail an otherwise valid MCP status query.
            pass

    def _owned(self, principal, request_id):
        self._allow(principal)
        record = self.ledger.get(request_id)
        pinned_transport(self.relay.transport, record["node"])
        if record["principal"] != principal:
            raise PermissionError("request belongs to another principal")
        return record

    def result(self, *, principal, request_id, cursor=0):
        self._owned(principal, request_id)
        return self.relay.result(request_id, cursor)

    def cancel(self, *, principal, request_id):
        self._owned(principal, request_id)
        return self.relay.cancel(request_id)
