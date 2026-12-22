"""Read-only comparison against one already authorized tools/list snapshot."""

import hashlib
import json
import re


_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_NAMES = {"type": "array", "items": {"type": "string", "pattern": "^" + _NAME.pattern + "$",
                                    "maxLength": 128}, "uniqueItems": True}
INSPECT_INPUT = {
    "type": "object",
    "properties": {
        "client_tools": {**_NAMES, "maxItems": 512,
                         "description": "Complete tools/list names without connector prefix."},
        "schema_tools": {**_NAMES, "maxItems": 16,
                         "description": "Return input schema SHA-256 for these live tools."},
    },
    "additionalProperties": False,
}


def validate_inspection(arguments):
    """Reject malformed snapshots before discovery. Never treat names as routes."""
    fields = INSPECT_INPUT["properties"]
    if type(arguments) is not dict or arguments.keys() - fields.keys():
        raise ValueError("invalid catalog request")
    for key, values in arguments.items():
        if (type(values) is not list or len(values) > fields[key]["maxItems"]
                or any(type(name) is not str or not _NAME.fullmatch(name) for name in values)
                or len(set(values)) != len(values)):
            raise ValueError("invalid catalog request")


def _fingerprint(schema):
    if type(schema) is not dict:
        return None
    encoded = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def contract_fingerprint(contracts):
    """Missing or non-encodable schema evidence must not break status."""
    if any(type(schema) is not dict for _, schema in contracts.values()):
        return None
    try:
        return _fingerprint(contracts)
    except (TypeError, ValueError, RecursionError):
        return None


def comparison(tools, arguments):
    """Only echo names from the public snapshot. Never infer cache state."""
    if not arguments:
        return {}
    live = {tool["name"]: tool.get("inputSchema") for tool in tools}
    result = {}
    if "client_tools" in arguments:
        client = set(arguments["client_tools"])
        missing = sorted(live.keys() - client)
        extra = len(client - live.keys())
        actions = []
        if extra:
            actions.append("Check mcp_source_status for partial discovery or removed tools.")
        if missing:
            actions.append("Refresh the connection and repeat tools/list with the same scope.")
        result["client_comparison"] = {
            "names_match": not missing and not extra,
            "missing_on_client": missing[:32],
            "missing_on_client_count": len(missing),
            "client_only_count": extra,
            "actions": actions,
        }
    if "schema_tools" in arguments:
        requested = set(arguments["schema_tools"])
        result["input_schema_sha256"] = {
            name: _fingerprint(live[name]) for name in sorted(requested & live.keys())
        }
        result["unlisted_schema_count"] = len(requested - live.keys())
    return result
