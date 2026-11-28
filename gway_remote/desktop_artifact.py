"""Internal owner-bound node producer. No public raw spool access.

Use the same independent compositor consent as #797; no new capture grant.
Only the fixed authenticated Watchtower peer may supply the verified principal.
"""
import json
import os
from pathlib import Path
import sys

from .artifact_store import ArtifactStore, CHUNK, MAX_IMAGE, png_manifest, valid_id, valid_owner
from .desktop_capture import read_consent, compositor_env, capture_png, CaptureDenied, CaptureFailed

ROOT = Path("/var/lib/gway-desktop-artifacts")
NAMES = ("stage", "manifest", "chunk", "discard")


def declarations():
    out = []
    for name in NAMES:
        props = {"artifact_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}
        if name == "chunk":
            props["offset"] = {"type": "integer", "minimum": 0, "maximum": MAX_IMAGE}
        out.append({"name": name, "description": "Internal owner-bound desktop artifact transfer: " + name,
                    "annotations": {"readOnlyHint": False, "destructiveHint": name == "discard"},
                    "inputSchema": {"type": "object", "properties": props,
                                    "required": list(props), "additionalProperties": False}})
    return out


def run(store, owner, name, args):
    valid_owner(owner)
    if name not in NAMES or type(args) is not dict or set(args) != (
            {"artifact_id", "offset"} if name == "chunk" else {"artifact_id"}):
        raise ValueError("invalid_arguments")
    aid = valid_id(args["artifact_id"])
    if name == "stage":
        consent = read_consent()
        env = compositor_env()
        record, created = store.reserve(owner, aid, artifact_id=aid)
        if not created:
            return record  # never replay a capture
        try:
            data = capture_png(env, scale=1.0, max_png=MAX_IMAGE)
            if read_consent() != consent:
                raise CaptureDenied("consent_changed")
            record = store.set_manifest(owner, aid, png_manifest(data))
            for offset in range(0, len(data), CHUNK):
                record = store.append(owner, aid, offset, data[offset:offset + CHUNK])
            if read_consent() != consent:
                raise CaptureDenied("consent_changed")
            return record
        except BaseException:
            store.delete(owner, aid)
            raise
    if name == "manifest":
        return store.info(owner, aid)
    if name == "chunk":
        return store.download(owner, aid, args["offset"])
    return store.delete(owner, aid)


def dispatch(method, params):
    if method == "initialize":
        return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "desktop-artifact", "version": "1"}}
    if method == "tools/list":
        return {"tools": declarations()}
    if method != "tools/call" or type(params) is not dict or set(params) != {"name", "arguments"}:
        raise ValueError("invalid_request")
    try:
        if os.environ.get("GWAY_PROVIDER_SCOPE") != "execute":
            raise PermissionError("execute_required")
        owner = valid_owner(os.environ.get("GWAY_PROVIDER_PRINCIPAL"))
        # This fixed store is pre-provisioned private to the existing node identity.
        store = ArtifactStore(ROOT, quota=64 * 1024 * 1024, ttl=900)
        value = run(store, owner, params["name"], params["arguments"])
        error = False
    except (PermissionError, CaptureDenied):
        value, error = {"error": "consent_or_permission_denied"}, True
    except LookupError:
        value, error = {"error": "not_found"}, True
    except (CaptureFailed, ValueError, TypeError, OSError, RuntimeError):
        value, error = {"error": "producer_unavailable"}, True
    return {"content": [{"type": "text", "text": json.dumps(value, separators=(",", ":"))}],
            "isError": error}


def main():
    while True:
        raw = sys.stdin.buffer.readline(8193)
        if not raw or len(raw) > 8192 or not raw.endswith(b"\n"):
            return
        request_id = None
        try:
            msg = json.loads(raw)
            if type(msg) is not dict or msg.get("jsonrpc") != "2.0":
                raise ValueError("invalid_request")
            if "id" not in msg:
                continue
            request_id = msg["id"]
            response = {"result": dispatch(msg.get("method"), msg.get("params", {}))}
        except (ValueError, TypeError, KeyError):
            response = {"error": {"code": -32602, "message": "Invalid producer request"}}
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, **response},
                         separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
