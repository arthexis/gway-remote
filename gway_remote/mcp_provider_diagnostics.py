"""Read-only node-owned MCP provider diagnosis (#549 B).

The root-owned installed provider registry remains the *only* authority for
registration and executable arguments. The optional Watchtower catalog is an
untrusted, sanitized snapshot supplied by the operator, not OAuth access.
No shell, SSH, installation, token, filesystem write or deployment is done.
"""
import json
import os
import re
import socket
import stat
from pathlib import Path

from .mcp_installed_providers import INSTALL_DIR, discover_installed_providers
from .mcp_node_providers import provider_list
from .mcp_tool_scope import required_scope

_SOURCE_ID = re.compile(r"[a-z][a-z0-9_]{1,39}\Z")
_MAX_CATALOG = 262144
_MAX_TOOLS = 4096
_RECEIPT_STATES = frozenset({"never_run", "running", "succeeded", "failed", "uncertain"})


def load_watchtower_catalog(path):
    """Read a bounded regular JSON snapshot, never an arbitrary device or symlink.

    It must contain the sanitized data from the existing read-only
    mcp_catalog_inspect tool, not a bearer or full MCP argument payload.
    """
    file = Path(path)
    # Open without following symlinks; fstat the actual descriptor to avoid
    # a check/open race. O_NONBLOCK prevents a swapped FIFO from hanging.
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ValueError("invalid_catalog_file") from exc
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= _MAX_CATALOG:
            raise ValueError("invalid_catalog_file")
        raw = stream.read(_MAX_CATALOG + 1)
    if len(raw) > _MAX_CATALOG:
        raise ValueError("oversized_catalog_file")
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("invalid_catalog_json") from exc
    # Validate the *actual* bounded mcp_catalog_inspect response, not a
    # permissive subset that could accept contradictory or missing provenance.
    if (type(value) is not dict
            or set(value) != {"schema", "discovery", "count", "tools"}
            or type(value["schema"]) is not int or value["schema"] != 1
            or value["discovery"] != "node_federation"
            or type(value["count"]) is not int
            or type(value["tools"]) is not list
            or len(value["tools"]) > _MAX_TOOLS
            or value["count"] != len(value["tools"])):
        raise ValueError("invalid_catalog_schema")
    seen = set()
    base_fields = {"name", "origin", "node", "source",
                   "classification", "required_scope"}
    for tool in value["tools"]:
        if (type(tool) is not dict
                or set(tool) not in (base_fields, base_fields | {"nodes", "legacy_alias"})
                or type(tool["name"]) is not str
                or not 0 < len(tool["name"]) <= 128
                or tool["name"] in seen
                or tool["origin"] not in ("builtin", "federated")
                or tool["classification"] not in ("read", "execute")
                or tool["required_scope"] != "gway:" + tool["classification"]):
            raise ValueError("invalid_catalog_schema")
        seen.add(tool["name"])
        extended = "nodes" in tool
        if tool["origin"] == "builtin":
            if extended or tool["node"] is not None or tool["source"] is not None:
                raise ValueError("invalid_catalog_schema")
            continue
        source = tool["source"]
        if type(source) is not str or not _SOURCE_ID.fullmatch(source):
            raise ValueError("invalid_catalog_schema")
        node = tool["node"]
        if extended:
            nodes = tool["nodes"]
            alias = tool["legacy_alias"]
            if (type(nodes) is not list or not nodes
                    or any(type(item) is not str or not item for item in nodes)
                    or nodes != sorted(set(nodes))
                    or node != (nodes[0] if len(nodes) == 1 else None)
                    or type(alias) is not bool
                    or (alias and (len(nodes) != 1 or node == "gway-001"))):
                raise ValueError("invalid_catalog_schema")
            prefix = node.replace("-", "_") + "_" + source if alias else source
        else:
            if type(node) is not str or not node:
                raise ValueError("invalid_catalog_schema")
            prefix = source if node == "gway-001" else node.replace("-", "_") + "_" + source
        if not tool["name"].startswith(prefix + "__"):
            raise ValueError("invalid_catalog_schema")
    return value


def _watchtower_compare(snapshot, source_id, node, advertised):
    """Compare names and scopes; *never* claim a caller's file is live proof."""
    if snapshot is None:
        return {"state": "unknown", "evidence": "not_supplied"}
    expected = {source_id + "__" + tool["name"]: "gway:" + required_scope(tool)
                for tool in advertised}
    observed = {}
    for row in snapshot["tools"]:
        if row["source"] != source_id:
            continue
        if row.get("legacy_alias") or node not in row.get("nodes", [row["node"]]):
            continue
        name = row["name"]
        if "nodes" not in row and node != "gway-001":
            prefix = node.replace("-", "_") + "_"
            if name.startswith(prefix):
                name = name[len(prefix):]
        if name in observed:
            return {"state": "differs_snapshot", "evidence": "caller_supplied_unverified"}
        observed[name] = row["required_scope"]
    return {"state": "matches_snapshot" if expected == observed else "differs_snapshot",
            "evidence": "caller_supplied_unverified", "expected_count": len(expected),
            "observed_count": len(observed)}


def check_provider(source_id, *, directory=INSTALL_DIR, node=None, watchtower_catalog=None,
                   discover=discover_installed_providers, list_providers=provider_list,
                   receipt_reader=None):
    """Summarize a local manifest, advertised tools, and historical receipt.

    Installed SHA stays unknown: a provider manifest and a historical deployment
    receipt do *not* prove a release is active. A caller-supplied Watchtower
    snapshot cannot upgrade that evidence.
    """
    if type(source_id) is not str or not _SOURCE_ID.fullmatch(source_id):
        raise ValueError("invalid_source_id")
    node = socket.gethostname() if node is None else node
    if type(node) is not str or not node:
        raise ValueError("invalid_node")
    report = {
        "schema": 1, "source_id": source_id, "node": node,
        "state": "unavailable", "code": None,
        "manifest": {"state": "unknown"},
        "executable": {"state": "unknown"},
        "catalog": {"state": "unknown", "tools": []},
        "watchtower": {"state": "unknown", "evidence": "not_supplied"},
        "deployment": {"state": "unknown"},
        "receipt": {"state": "unknown", "evidence": "historical_only"},
        "installed_release": {"sha": None, "state": "unverified"},
    }
    try:
        registrations = discover(directory)
    except (OSError, ValueError, TypeError, KeyError):
        report["code"] = "registry_invalid_or_unreadable"
        report["manifest"] = {"state": "invalid_or_unreadable"}
        return report
    matches = [reg for reg in registrations if reg.source_id == source_id and reg.enabled]
    if len(matches) != 1:
        report["code"] = "provider_not_installed"
        report["manifest"] = {"state": "not_installed"}
        return report
    registration = matches[0]
    report["manifest"] = {"state": "valid", "revision": registration.revision}
    report["executable"] = {"state": "validated_by_manifest_parser"}
    if registration.deployment is None:
        report["deployment"] = {"state": "not_declared"}
        report["receipt"] = {"state": "not_applicable"}
    else:
        report["deployment"] = {"state": "declared",
                                "target_revision": registration.deployment["revision"]}
        if receipt_reader is None:
            from .mcp_deployment_broker import status as receipt_reader
        try:
            from .mcp_deployment_contract import validate_deployment
            receipt = receipt_reader(source_id, resolve=lambda _: validate_deployment(
                registration.deployment))
            state = receipt.get("state") if type(receipt) is dict else None
            if state not in _RECEIPT_STATES:
                raise ValueError("unexpected_receipt_state")
            report["receipt"] = {"state": state, "evidence": "historical_only"}
        except (OSError, ValueError, PermissionError, KeyError, TypeError):
            report["receipt"] = {"state": "unknown", "evidence": "historical_only"}
    # tools/list is the only provider invocation here. Never dispatch a tool.
    try:
        output = list_providers((registration,), node_id=node)
        entries = output["providers"]
        if type(entries) is not list or len(entries) != 1:
            raise ValueError("invalid_provider_catalog")
        entry = entries[0]
        if (entry.get("provider") != source_id or entry.get("status") != "available"
                or type(entry.get("tools")) is not list):
            report["code"] = "provider_discovery_unavailable"
            report["catalog"] = {"state": "unavailable", "tools": []}
            return report
        advertised = entry["tools"]
        tools = [{"name": tool["name"], "required_scope": "gway:" + required_scope(tool)}
                 for tool in advertised]
        report["catalog"] = {"state": "available", "tools": tools}
        report["watchtower"] = _watchtower_compare(
            watchtower_catalog, source_id, node, advertised)
        report["state"] = "available"
        if report["watchtower"]["state"] == "differs_snapshot":
            report["code"] = "catalog_snapshot_mismatch"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, TimeoutError):
        report["code"] = "provider_discovery_unavailable"
        report["catalog"] = {"state": "unavailable", "tools": []}
    return report


def format_provider_check(report):
    lines = [f"MCP provider: {report['source_id']} on {report['node']}",
             f"Provider: {report['state']}",
             f"Manifest: {report['manifest']['state']}",
             f"Executable: {report['executable']['state']}",
             f"Catalog: {report['catalog']['state']} ({len(report['catalog']['tools'])} tools)",
             f"Watchtower: {report['watchtower']['state']} ({report['watchtower']['evidence']})",
             f"Deployment: {report['deployment']['state']}",
             f"Receipt: {report['receipt']['state']} (historical, not installed proof)",
             "Installed release SHA: unverified"]
    if report["code"]:
        lines.append("Diagnostic code: " + report["code"])
    return "\n".join(lines)
