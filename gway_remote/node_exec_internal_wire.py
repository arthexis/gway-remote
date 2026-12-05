"""Envelope shapes shared by the receiver and internal RPC implementations."""

OWNER_OPS = {"provider_owner_read": "read", "provider_owner_execute": "execute"}
OWNER_FIELDS = {
    "operation", "node", "request_id", "provider", "tool", "arguments",
    "principal", "issued_at", "arguments_sha256",
}

_COORDINATION_FIELDS = frozenset({"operation", "node", "request_id", "epoch"})
_RECEIPT_FIELDS = _COORDINATION_FIELDS | {"watch_id", "spec_digest"}
COORDINATION_OPS = {
    "agentops_coordination_snapshot": _COORDINATION_FIELDS,
    "agentops_coordination_apply": _COORDINATION_FIELDS | {"decisions"},
    "agentops_receipt_query": _RECEIPT_FIELDS,
    "agentops_receipt_apply": _RECEIPT_FIELDS | {"receipt"},
}
