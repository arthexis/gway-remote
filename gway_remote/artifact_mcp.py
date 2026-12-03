"""Watchtower-local MCP API and bounded pull via the existing owner-bound relay."""
import base64
import io
import json
import sqlite3

from .artifact_store import CHUNK, MAX_IMAGE, manifest, valid_id

ID = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
NODE = {"type": "string", "enum": ["gway-001"]}


def tool(name, description, props, required, read=True, destructive=False):
    return {"name": name, "description": description,
            "annotations": {"readOnlyHint": read, "destructiveHint": destructive},
            "inputSchema": {"type": "object", "properties": props, "required": required,
                            "additionalProperties": False}}


ARTIFACT_TOOLS = (
    tool("desktop__capture", "Capture full desktop into a private pending Watchtower artifact. Reuse request_id to reconcile; never replay capture.",
         {"node": NODE, "request_id": ID}, ["node", "request_id"], False),
    tool("artifact__collect", "Resume one bounded authenticated transfer chunk of a pending desktop artifact.",
         {"artifact_id": ID}, ["artifact_id"], False),
    tool("artifact__info", "Read your private artifact receipt.", {"artifact_id": ID}, ["artifact_id"]),
    tool("artifact__preview", "View a bounded image preview of your available artifact.", {"artifact_id": ID}, ["artifact_id"]),
    tool("artifact__download", "Read an available private artifact in 64 KiB chunks. Verify final SHA-256.",
         {"artifact_id": ID, "offset": {"type": "integer", "minimum": 0, "maximum": MAX_IMAGE}}, ["artifact_id"]),
    tool("artifact__list", "List only your unexpired private artifacts.", {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}, []),
    tool("artifact__delete", "Revoke and delete your artifact; separately purge its node staging copy.",
         {"artifact_id": ID}, ["artifact_id"], False, True),
)
ARTIFACT_NAMES = frozenset(t["name"] for t in ARTIFACT_TOOLS)
EXEC_NAMES = frozenset(("desktop__capture", "artifact__collect", "artifact__delete"))
INTERNAL_SOURCE = "desktop_artifact"


class ArtifactAPI:
    def __init__(self, store, registry, transport):
        self.store, self.registry, self.transport = store, registry, transport

    def _rpc(self, owner, operation, aid, **args):
        reply = self.transport.invoke_principal("gway-001",
            {"provider": INTERNAL_SOURCE, "tool": operation, "arguments": {"artifact_id": aid, **args}},
            trusted_scope="execute", verified_principal=owner)
        if (type(reply) is not dict or set(reply) != {"content", "isError"} or
                type(reply["isError"]) is not bool or type(reply["content"]) is not list or len(reply["content"]) != 1):
            raise ValueError("invalid_producer_response")
        part = reply["content"][0]
        if type(part) is not dict or set(part) != {"type", "text"} or part["type"] != "text":
            raise ValueError("invalid_producer_response")
        value = json.loads(part["text"])
        if reply["isError"]:
            raise RuntimeError("producer_unavailable")
        if type(value) is not dict or value.get("artifact_id") != aid:
            raise ValueError("uncorrelated_producer_response")
        return value

    def capture(self, owner, request_id):
        record, created = self.store.reserve(owner, request_id)
        if not created:
            return record
        aid = record["artifact_id"]
        # A lost or denied response leaves a pending receipt. Only collect can
        # reconcile it; no automatic repeat of the compositor action.
        try:
            value = self._rpc(owner, "stage", aid)
            if value.get("status") == "available":
                record = self.store.set_manifest(owner, aid, manifest(
                    {k: value[k] for k in ("size", "sha256", "width", "height")}))
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            record = {**record, "transfer_state": "stage_unconfirmed"}
        return record

    def collect(self, owner, aid):
        record = self.store.info(owner, aid)
        if record["status"] == "available":
            return record
        if record["size"] is None:
            value = self._rpc(owner, "manifest", aid)
            if value.get("status") != "available":
                return {**record, "transfer_state": "source_not_ready"}
            record = self.store.set_manifest(owner, aid, manifest(
                {k: value[k] for k in ("size", "sha256", "width", "height")}))
        offset = record["received"]
        chunk = self._rpc(owner, "chunk", aid, offset=offset)
        if (chunk.get("status") != "available" or chunk.get("offset") != offset or
                any(chunk.get(k) != record[k] for k in ("size", "sha256", "width", "height"))):
            raise ValueError("chunk_manifest_mismatch")
        encoded = chunk.get("data")
        if type(encoded) is not str or len(encoded) > 4 * ((CHUNK + 2) // 3):
            raise ValueError("invalid_chunk")
        data = base64.b64decode(encoded, validate=True)
        expected = min(CHUNK, record["size"] - offset)
        if len(data) != expected or chunk.get("next_offset") != (
                offset + expected if offset + expected < record["size"] else None):
            raise ValueError("invalid_chunk")
        record = self.store.append(owner, aid, offset, data)
        if record["status"] == "available":
            try:
                self._rpc(owner, "discard", aid)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                record = {**record, "source_cleanup": "expires_on_node"}
        return record

    def delete(self, owner, aid):
        record = self.store.delete(owner, aid)
        try:
            self._rpc(owner, "discard", aid)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            record["source_cleanup"] = "expires_on_node"
        return record


def preview(data):
    # Decode trusted compositor PNG with a fixed pixel cap already validated
    # by the store; never return an oversized image via MCP.
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        if image.format != "PNG" or image.width * image.height > 32_000_000:
            raise ValueError("invalid_png")
        image.thumbnail((960, 540))
        image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=70)
        if out.tell() > 140_000:
            image.thumbnail((480, 270))
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=60)
    payload = out.getvalue()
    if len(payload) > 140_000:
        raise ValueError("preview_too_large")
    return {"content": [{"type": "image", "mimeType": "image/jpeg",
                         "data": base64.b64encode(payload).decode("ascii")}], "isError": False}


def call_artifact(api, name, args, credential, scope):
    try:
        if name not in ARTIFACT_NAMES or type(args) is not dict:
            raise ValueError("invalid_arguments")
        if name in EXEC_NAMES and scope != "execute":
            raise PermissionError("execute_required")
        owner = api.registry.federated_principal(credential, scope=scope)
        if name == "desktop__capture":
            if set(args) != {"node", "request_id"} or args["node"] != "gway-001":
                raise ValueError("invalid_arguments")
            value = api.capture(owner, valid_id(args["request_id"]))
        elif name == "artifact__list":
            if set(args) - {"limit"}:
                raise ValueError("invalid_arguments")
            value = {"items": api.store.list(owner, args.get("limit", 20))}
        else:
            if set(args) - ({"artifact_id", "offset"} if name == "artifact__download" else {"artifact_id"}) or "artifact_id" not in args:
                raise ValueError("invalid_arguments")
            aid = valid_id(args["artifact_id"])
            if name == "artifact__info":
                value = api.store.info(owner, aid)
            elif name == "artifact__download":
                value = api.store.download(owner, aid, args.get("offset", 0))
            elif name == "artifact__preview":
                return preview(api.store.whole(owner, aid))
            elif name == "artifact__delete":
                value = api.delete(owner, aid)
            else:
                value = api.collect(owner, aid)
        error = False
    except PermissionError:
        value, error = {"error": "forbidden"}, True
    except LookupError:
        value, error = {"error": "not_found"}, True
    except (ValueError, TypeError, KeyError):
        value, error = {"error": "invalid_or_conflicting_request"}, True
    except (OSError, RuntimeError, ImportError, sqlite3.Error):
        value, error = {"error": "artifact_unavailable"}, True
    return {"content": [{"type": "text", "text": json.dumps(value, separators=(",", ":"))}],
            "isError": error}
