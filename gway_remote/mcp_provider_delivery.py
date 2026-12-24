"""Bounded evidence for reviewed provider calls over the pinned SSH wire.

An exit status alone says nothing about remote dispatch. A complete correlated
reply is evidence of a reply, not permission to return success or replay.
"""
import json
import os
import re
import sys
import time

from .mcp_provider_deadlines import ssh_read_deadline

MAX_REPLY_BYTES = 131072
# One 140,000-byte JPEG expands to 186,668 base64 bytes. Reserve bounded
# space for the correlated JSON envelope and optional capture coordinates.
MAX_CAPTURE_REPLY_BYTES = 192 * 1024
MAX_DIAGNOSTIC_BYTES = 16384
_REPLY_STATES = frozenset({"absent", "invalid", "correlated_result", "correlated_error"})
_SSH_HINTS = frozenset({"absent", "unclassified", "host_key", "authentication",
                        "connection_setup", "connection_lost"})


class NodeReplyTooLarge(ValueError):
    def __init__(self, size, limit):
        super().__init__("node response exceeds limit")
        self.size = size
        self.limit = limit


def reply_limit(payload):
    if (payload.get("operation") in ("provider_call", "provider_read")
            and payload.get("provider") in ("webos", "android", "desktop")
            and payload.get("tool") == "capture"):
        return MAX_CAPTURE_REPLY_BYTES
    return MAX_REPLY_BYTES


def reviewed_operation(payload):
    if (payload.get("operation") in ("provider_read", "provider_call")
            and ssh_read_deadline(payload.get("provider"), payload.get("tool")) is not None):
        return payload["provider"] + "_" + payload["tool"]
    return None


class ProviderSSHExit(RuntimeError):
    """Safe correlation for a provider call whose pinned SSH process exited."""

    def __init__(self, node, request_id, returncode, *, reply_state=None, ssh_hint=None):
        super().__init__("provider_ssh_exit")
        self.node = node
        self.request_id = request_id
        self.returncode = returncode
        self.reply_state = reply_state if reply_state in _REPLY_STATES else None
        self.ssh_hint = ssh_hint if ssh_hint in _SSH_HINTS else None

    @property
    def reply_exit(self):
        # Mixed evidence with a denial hint remains fail-closed. Even a complete
        # matching reply is not returned to the caller after a nonzero exit.
        return (self.returncode == 255
                and self.reply_state in ("correlated_result", "correlated_error")
                and self.ssh_hint not in ("host_key", "authentication"))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate reply key")
        result[key] = value
    return result


def reply_state(stdout, node, request_id):
    """Inspect only the complete, bounded, node/ID-bound wire envelope."""
    if stdout is None or stdout == b"":
        return "absent"
    if (type(stdout) is not bytes or len(stdout) > MAX_REPLY_BYTES
            or not stdout.endswith(b"\n")):
        return "invalid"
    try:
        reply = json.loads(stdout, object_pairs_hook=_unique_object)
    except (ValueError, TypeError, RecursionError):
        return "invalid"
    if (type(reply) is not dict or reply.get("node") != node
            or reply.get("request_id") != request_id):
        return "invalid"
    if set(reply) == {"node", "request_id", "result"}:
        return "correlated_result"
    if (set(reply) == {"node", "request_id", "error"}
            and reply["error"] == "provider_timeout"):
        return "correlated_error"
    return "invalid"


def ssh_hint(stderr):
    """Fixed hints only; remote stderr can imitate local OpenSSH messages.

    Never use a hint to assert dispatch state, authorize, or translate a bare
    exit to 503. Verify actual authentication/host-key failures independently.
    """
    if stderr is None or stderr == b"":
        return "absent"
    if type(stderr) is not bytes or len(stderr) > MAX_DIAGNOSTIC_BYTES:
        return "unclassified"
    lines = stderr.splitlines()
    if any(line == b"Host key verification failed." or
           line == b"WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"
           for line in lines):
        return "host_key"
    if any(re.fullmatch(rb"[^\r\n]{1,256}: Permission denied \([a-z,-]+\)\.", line)
           for line in lines):
        return "authentication"
    if any(re.fullmatch(rb"ssh: connect to host [^\r\n]{1,256} port [0-9]+: "
                         rb"(Connection refused|Connection timed out|No route to host|Network is unreachable)",
                         line) for line in lines):
        return "connection_setup"
    if any(line == b"client_loop: send disconnect: Broken pipe" or
           re.fullmatch(rb"Connection (?:closed|reset) by [^\r\n]{1,256} port [0-9]+", line)
           for line in lines):
        return "connection_lost"
    return "unclassified"


def gateway_receipt(payload, phase, started, *, failure=None):
    operation = reviewed_operation(payload)
    if operation is None:
        return
    row = {"request_id": payload["request_id"], "node": payload["node"],
           "operation": operation, "phase": phase, "gateway_pid": os.getpid(),
           "elapsed_ms": int((time.monotonic() - started) * 1000)}
    if failure is not None:
        row.update(ssh_exit_status=failure.returncode,
                   reply_state=failure.reply_state, ssh_hint=failure.ssh_hint)
    try:
        print("gway_provider_ssh " + json.dumps(row, separators=(",", ":")),
              file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass
