"""Private, bounded timing for selected, explicitly targeted 001 RPCs."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import time

_NODE = "gway-001"
_KEYS = ("BACK", "HOME", "WAKEUP")
_ACTIVE = ContextVar("android_path_timings", default=None)
_LIMITS = {
    "discovery_provider_ms": 120_000,
    "forward_transport_ms": 120_000,
    "node_dispatch_ms": 120_000,
    "provider_initialize_ms": 120_000,
    "provider_list_ms": 120_000,
    "provider_handler_ms": 120_000,
    "usb_ms": 120_000,
    "usb_input_ms": 120_000,
    "usb_calls": 16,
}
NODE_FIELDS = frozenset(_LIMITS) - {"discovery_provider_ms", "forward_transport_ms"}
STATUS_FIELDS = frozenset({
    "node_protocol_ms", "node_registry_ms", "provider_initialize_ms",
    "provider_list_ms", "provider_handler_ms",
})
_LIMITS.update(node_protocol_ms=120_000, node_registry_ms=120_000)


def agentops_status_targeted(node, operation, provider, tool, arguments):
    return (node == _NODE and operation == "provider_read" and provider == "agentops"
            and tool == "status" and type(arguments) is dict and not arguments)


def paired_status_phases(request_bytes, response_bytes, post_auth_ms):
    """Correlate durations, never timestamps or provider output, on the private wire."""
    if type(post_auth_ms) is not int or not 0 <= post_auth_ms <= 120_000:
        return None
    try:
        req, reply = json.loads(request_bytes), json.loads(response_bytes)
    except (TypeError, ValueError, UnicodeError):
        return None
    if type(req) is not dict or type(reply) is not dict:
        return None
    if not agentops_status_targeted(*(req.get(k) for k in (
            "node", "operation", "provider", "tool", "arguments"))):
        return None
    from .agentops_invocation_trace import valid_id
    rid = req.get("request_id")
    if not valid_id(rid) or reply.get("request_id") != rid or reply.get("node") != _NODE:
        return None
    phases = valid_values(reply.get("agentops_status_timing"), STATUS_FIELDS)
    if set(phases) != STATUS_FIELDS:
        return None
    accounted = sum(v for k, v in phases.items() if k != "node_protocol_ms")
    if accounted > phases["node_protocol_ms"] or phases["node_protocol_ms"] > post_auth_ms:
        return None
    return dict(phases, protocol_other_ms=phases["node_protocol_ms"] - accounted,
                outside_node_protocol_ms=post_auth_ms - phases["node_protocol_ms"])
USB_FIELDS = frozenset({"usb_ms", "usb_input_ms", "usb_calls"})


def expected_scope(tool, arguments):
    if type(arguments) is not dict:
        return None
    if tool == "status" and not arguments:
        return "read"
    if tool == "key" and set(arguments) == {"key"} and arguments["key"] in _KEYS:
        return "execute"
    return None


def targeted(node, provider, tool, arguments):
    return (node == _NODE and provider == "android"
            and expected_scope(tool, arguments) is not None)


def start():
    stages = {}
    return stages, _ACTIVE.set(stages)


def stop(token):
    _ACTIVE.reset(token)


@contextmanager
def collect():
    stages, token = start()
    try:
        yield stages
    finally:
        stop(token)


def elapsed(started_ns):
    return (time.monotonic_ns() - started_ns) // 1_000_000


def valid_values(data, fields):
    if type(data) is not dict or not set(data) <= fields:
        return {}
    return {key: value for key, value in data.items()
            if type(value) is int and 0 <= value <= _LIMITS[key]}


def record(key, value):
    stages = _ACTIVE.get()
    if stages is not None and type(value) is int and 0 <= value <= _LIMITS[key]:
        stages[key] = value


def merge(data, fields):
    for key, value in valid_values(data, fields).items():
        record(key, value)


def usb_started():
    return time.monotonic_ns() if _ACTIVE.get() is not None else None


def usb_finished(started_ns, *, is_input):
    if started_ns is not None:
        stages = _ACTIVE.get()
        ms = elapsed(started_ns)
        record("usb_ms", stages.get("usb_ms", 0) + ms)
        record("usb_calls", stages.get("usb_calls", 0) + 1)
        if is_input:
            record("usb_input_ms", stages.get("usb_input_ms", 0) + ms)
