"""Fixed owner-authenticated operational metadata RPC; no generic administration."""
from http.client import HTTPConnection, HTTPException
import json

from .node_registry_inventory import (
    NODE, ENVIRONMENTS, MAINTENANCE_POLICIES, _validate_declaration, set_metadata,
)

INTERNAL_PATH = "/internal/node-operational-metadata"
MAX_METADATA_BYTES = 8192
OWNER_PORT = 8788

METADATA_TOOL = {
    "name": "node_metadata_set",
    "description": "Set or explicitly clear an enrolled node's operational metadata using the existing authenticated owner credential. No execution grant or service change.",
    "annotations": {"readOnlyHint": False, "idempotentHint": True},
    "_meta": {"securitySchemes": [{"type": "oauth2", "scopes": ["gway:execute"]}]},
    "inputSchema": {"type": "object", "additionalProperties": False,
        "required": ["node", "declaration"], "properties": {
            "node": {"type": "string"},
            "declaration": {"type": ["object", "null"], "additionalProperties": False,
                "required": ["environment", "roles", "purpose", "location", "maintenance_policy"],
                "properties": {
                    "environment": {"type": "string", "enum": sorted(ENVIRONMENTS)},
                    "roles": {"type": "array", "minItems": 1, "maxItems": 16,
                              "items": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"}},
                    "purpose": {"type": "string", "maxLength": 240},
                    "location": {"type": "string", "maxLength": 96},
                    "maintenance_policy": {"type": "string", "enum": sorted(MAINTENANCE_POLICIES)}
                }}
        }}
}


def decode_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result
    def invalid(_):
        raise ValueError("invalid constant")
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def validate_args(args):
    if type(args) is not dict or set(args) != {"node", "declaration"}:
        raise ValueError("invalid metadata arguments")
    node = args["node"]
    if type(node) is not str or not NODE.fullmatch(node):
        raise ValueError("invalid node")
    declaration = args["declaration"]
    return {"node": node, "declaration": _validate_declaration(declaration)
            if declaration is not None else None}


def apply_owner_metadata(verifier, token, args, *, ledger):
    verifier.owner_execution_principal(token)
    checked = validate_args(args)
    metadata = set_metadata(checked["node"], checked["declaration"], ledger=ledger)
    return {"node": checked["node"], "operational_metadata": metadata,
            "persisted": True, "inventory_refresh": "periodic"}


def call_owner_metadata(token, args):
    """Gateway never opens the root database or follows redirects/proxies."""
    checked = validate_args(args)
    raw = json.dumps(checked, separators=(",", ":")).encode()
    if len(raw) > MAX_METADATA_BYTES:
        raise ValueError("metadata request too large")
    conn = HTTPConnection("127.0.0.1", OWNER_PORT, timeout=20)
    try:
        conn.request("POST", INTERNAL_PATH, body=raw, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise PermissionError("owner metadata update rejected")
        payload = response.read(MAX_METADATA_BYTES + 1)
        if len(payload) > MAX_METADATA_BYTES:
            raise ValueError("metadata reply too large")
        result = decode_json(payload)
        if (type(result) is not dict or set(result) != {
                "node", "operational_metadata", "persisted", "inventory_refresh"}
                or result["node"] != checked["node"] or result["persisted"] is not True
                or result["inventory_refresh"] != "periodic"):
            raise ValueError("uncorrelated metadata reply")
        from .node_registry_inventory import _public_metadata, _unknown_metadata, METADATA_FIELDS
        metadata = result["operational_metadata"]
        if checked["declaration"] is None:
            if metadata != _unknown_metadata():
                raise ValueError("uncorrelated clear reply")
        elif (_public_metadata(metadata) != metadata or metadata.get("status") != "owner-declared"
              or {key: metadata[key] for key in METADATA_FIELDS} != checked["declaration"]):
            raise ValueError("uncorrelated declaration reply")
        return result
    except (HTTPException, OSError):
        # A lost response does not establish whether persistence occurred.
        # Never replay a write automatically.
        raise ValueError("metadata outcome unavailable") from None
    finally:
        conn.close()
