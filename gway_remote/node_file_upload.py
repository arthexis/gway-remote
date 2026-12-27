"""Bounded upload wire contract shared by the authenticated bridge and node."""
import base64
import hashlib
import re
import subprocess
import sys

from .node_exec_contract import validate_request_id

CHUNK = 36 * 1024
MAX_SIZE = 64 * 1024 * 1024
ACTIONS = ("begin", "append", "status", "complete", "cancel")
BASE = {"node", "request_id", "action", "destination", "size", "sha256"}
TOOL = {
    "name": "node_file_upload",
    "description": "Stage bytes privately without executing. Repeat manifest on every call. "
                   "Append base64 chunks at the returned offset, then complete to verify SHA-256.",
    "inputSchema": {"type": "object", "additionalProperties": False, "required": sorted(BASE),
                    "properties": {
                        "node": {"type": "string", "pattern": "^gway-[0-9]{3}$"},
                        "request_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                        "action": {"type": "string", "enum": list(ACTIONS)},
                        "destination": {"type": "string", "enum": ["staging"]},
                        "size": {"type": "integer", "minimum": 0, "maximum": MAX_SIZE},
                        "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                        "offset": {"type": "integer", "minimum": 0, "maximum": MAX_SIZE},
                        "data": {"type": "string", "maxLength": CHUNK * 4 // 3}}},
    "annotations": {"readOnlyHint": False},
}


def validate(args):
    if type(args) is not dict or args.get("action") not in ACTIONS:
        raise ValueError("invalid upload action")
    append = args["action"] == "append"
    if set(args) != (BASE | {"offset", "data"} if append else BASE):
        raise ValueError("invalid upload fields")
    validate_request_id(args["request_id"])
    if (type(args["node"]) is not str or not re.fullmatch(r"gway-[0-9]{3}", args["node"])
            or args["node"] == "gway-000" or args["destination"] != "staging"
            or type(args["size"]) is not int or not 0 <= args["size"] <= MAX_SIZE
            or type(args["sha256"]) is not str or not re.fullmatch("[0-9a-f]{64}", args["sha256"])):
        raise ValueError("invalid upload manifest")
    if append:
        encoded = args["data"]
        if type(encoded) is not str or not 0 < len(encoded) <= CHUNK * 4 // 3:
            raise ValueError("invalid chunk")
        chunk = base64.b64decode(encoded, validate=True)
        if (type(args["offset"]) is not int or not 0 <= args["offset"] < args["size"]
                or len(chunk) != min(CHUNK, args["size"] - args["offset"])):
            raise ValueError("invalid chunk range")
        return chunk


def transfer_key(principal, node, rid):
    if type(principal) is not str or not 1 <= len(principal) <= 128:
        raise PermissionError("missing principal")
    return hashlib.sha256(f"{node}:{rid}:{principal}".encode()).hexdigest()


def receive(args, key):
    chunk = validate(args)
    if type(key) is not str or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("invalid transfer key")
    result = {k: args[k] for k in BASE}
    if sys.platform != "linux":
        return dict(result, status="unsupported")
    from .node_upload_storage import stage
    try:
        return dict(result, **stage(args, key, chunk))
    except BlockingIOError:
        return dict(result, status="busy")
    except OSError:
        return dict(result, status="storage_error")


def forward(execution, principal, audience, args):
    validate(args)
    execution._allow(principal)
    if args["node"] != audience:
        raise PermissionError("upload denied")
    execution._current_eligibility(audience)
    rid = args["request_id"]
    key = transfer_key(principal, audience, rid)
    try:
        reply = execution.relay.transport.invoke(
            {"operation": "file_upload", "node": audience, "request_id": rid,
             "key": key, "upload": args})
    except subprocess.SubprocessError:
        raise RuntimeError("upload transport unavailable") from None
    if type(reply) is not dict or any(reply.get(k) != args[k] for k in BASE):
        raise PermissionError("uncorrelated upload receipt")
    status = reply.get("status")
    fields = BASE | {"status"}
    if status in ("partial", "complete"):
        fields.add("offset")
        if type(reply.get("offset")) is not int or not 0 <= reply["offset"] <= args["size"]:
            raise ValueError("invalid upload offset")
        if status == "complete":
            fields.add("path")
            if reply["offset"] != args["size"] or reply.get("path") != f".gway-uploads/{key}/payload":
                raise ValueError("invalid upload path")
    elif status not in ("cancelled", "missing", "conflict", "capacity", "busy", "unsupported",
                        "storage_error", "incomplete", "digest_mismatch"):
        raise ValueError("invalid upload status")
    if set(reply) != fields:
        raise ValueError("invalid upload receipt")
    return reply
