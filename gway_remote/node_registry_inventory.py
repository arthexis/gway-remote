"""Derived read-only node inventory for MCP and Ansible from Watchtower enrollment.

Enrollment SQLite is the sole authority for registered identity. A root-owned,
short-lived snapshot crosses the privilege boundary to the read-only MCP
gateway; neither MCP nor Ansible can add or approve a node here.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import grp
import ipaddress
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
import tempfile

from .node_inspection import snapshot_from_path
from .wireguard_satellite import DEVICE_RE

LEDGER = Path("/var/lib/gway-remote/watchtower/ledger.sqlite3")
SNAPSHOT = Path("/var/lib/gway-mcp-auth/node-inventory.json")
READER_GROUP = "gway-mcp-read"
MAX_BYTES = 131072
MAX_AGE_SECONDS = 120
NODE = DEVICE_RE
ENVIRONMENTS = {"production", "staging", "development", "laboratory", "contingency"}
MAINTENANCE_POLICIES = {"explicit-approval-required", "production-protected", "lab-eligible"}
ROLE = re.compile(r"[a-z][a-z0-9-]{0,47}")
METADATA_FIELDS = {"environment", "roles", "purpose", "location", "maintenance_policy"}
METADATA_DDL = """CREATE TABLE IF NOT EXISTS node_operational_metadata (
    device TEXT PRIMARY KEY,
    wireguard_identity TEXT NOT NULL,
    host_public_key TEXT NOT NULL,
    enrollment_binding TEXT NOT NULL,
    declaration TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _age(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError("naive timestamp")
        seconds = (datetime.now(timezone.utc) - dt).total_seconds()
        if not -60 <= seconds <= MAX_AGE_SECONDS:
            raise ValueError("stale node inventory")
    except (TypeError, ValueError) as exc:
        raise ValueError("stale or invalid node inventory") from exc


def _identity(row):
    if type(row) is not dict or row.get("state") != "active":
        return False
    host = row.get("host_identity")
    if type(host) is not dict or host.get("state") != "active":
        return False
    if host.get("node") != row.get("node") or host.get("wireguard_identity") != row.get("wireguard_identity"):
        return False
    try:
        expiry = datetime.fromisoformat(host["valid_until"])
        if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
            return False
    except (KeyError, ValueError, TypeError):
        return False
    return bool(host.get("host_public_key"))


def _grants(ledger):
    """Read eligibility from the SAME authoritative enrollment database, never a second registry."""
    path = Path(ledger)
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_eligibility'").fetchone():
            return {}
        return {node: (key, enabled == 1) for node, key, enabled in db.execute(
            "SELECT device,host_public_key,enabled FROM execution_eligibility")}


def _validate_declaration(value):
    """Only explicitly reviewed, MCP-visible labels; no private configuration."""
    if type(value) is not dict or set(value) != METADATA_FIELDS:
        raise ValueError("invalid operational metadata fields")
    environment, roles, policy = value["environment"], value["roles"], value["maintenance_policy"]
    if (type(environment) is not str or environment not in ENVIRONMENTS
            or type(policy) is not str or policy not in MAINTENANCE_POLICIES
            or (policy == "lab-eligible" and environment != "laboratory")
            or (environment == "production" and policy != "production-protected")
            or type(roles) is not list or not 1 <= len(roles) <= 16
            or any(type(role) is not str or not ROLE.fullmatch(role) for role in roles)
            or len(set(roles)) != len(roles)):
        raise ValueError("invalid operational classification")
    for key, limit in (("purpose", 240), ("location", 96)):
        label = value[key]
        if (type(label) is not str or not 1 <= len(label) <= limit
                or label != label.strip()
                or not all(ch.isalnum() or ch in " .,-_()" for ch in label)):
            raise ValueError("invalid operational label")
    return {**value, "roles": sorted(roles)}


def _unknown_metadata():
    return {"status": "unclassified", "source": None, "updated_at": None,
            "environment": None, "roles": [], "purpose": None, "location": None,
            "maintenance_policy": None}


def _public_metadata(value):
    if type(value) is not dict or value.get("status") != "owner-declared":
        return _unknown_metadata()
    try:
        if set(value) != METADATA_FIELDS | {"status", "source", "updated_at"}:
            raise ValueError("unexpected operational metadata")
        if value["source"] != "watchtower-owner-declaration":
            raise ValueError("invalid operational metadata source")
        stamp = datetime.fromisoformat(value["updated_at"])
        if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
            raise ValueError("invalid operational metadata timestamp")
        declaration = _validate_declaration({key: value[key] for key in METADATA_FIELDS})
        return {**declaration, "status": "owner-declared", "source": value["source"],
                "updated_at": value["updated_at"]}
    except (TypeError, ValueError, KeyError, OverflowError):
        return _unknown_metadata()


def _metadata_rows(ledger):
    with sqlite3.connect(Path(ledger).resolve().as_uri() + "?mode=ro", uri=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='node_operational_metadata'").fetchone():
            return {}
        return {node: (wg, key, binding, raw, stamp)
                for node, wg, key, binding, raw, stamp in db.execute(
                    "SELECT device,wireguard_identity,host_public_key,enrollment_binding,"
                    "CASE WHEN typeof(declaration)='text' AND length(declaration)<=4096 THEN declaration END,"
                    "updated_at FROM node_operational_metadata")}


def _project_metadata(row, stored):
    if stored is None or not _identity(row):
        return _unknown_metadata()
    wg, key, binding, raw, stamp = stored
    identity = row["host_identity"]
    if not binding or (wg, key, binding) != (identity["wireguard_identity"],
            identity["host_public_key"], identity["enrollment_binding"]):
        return _unknown_metadata()
    try:
        declaration = _validate_declaration(json.loads(raw))
        return _public_metadata({**declaration, "status": "owner-declared",
                                 "source": "watchtower-owner-declaration", "updated_at": stamp})
    except (TypeError, ValueError, KeyError, RecursionError):
        return _unknown_metadata()


def set_metadata(node, declaration, *, ledger=LEDGER):
    """Root-owned declaration bound to the current enrolled identity; never a grant."""
    if os.geteuid() != 0:
        raise PermissionError("Watchtower operational metadata requires root")
    if type(node) is not str or not NODE.fullmatch(node):
        raise ValueError("invalid node")
    data = _validate_declaration(declaration) if declaration is not None else None
    path = Path(ledger)
    if path.is_symlink() or not path.is_file():
        raise PermissionError("unsafe enrollment ledger")
    with sqlite3.connect(path, timeout=15) as db:
        db.execute("BEGIN IMMEDIATE")
        device = db.execute("SELECT public_key,state FROM devices WHERE device=?", (node,)).fetchone()
        if device is None or device[1] != "active":
            raise PermissionError("node must be actively enrolled")
        db.execute(METADATA_DDL)
        if data is None:
            db.execute("DELETE FROM node_operational_metadata WHERE device=?", (node,))
            return _unknown_metadata()
        identity = db.execute(
            "SELECT wireguard_identity,host_public_key,enrollment_binding,state,valid_until "
            "FROM host_identities WHERE device=?", (node,)).fetchone()
        if (not identity or identity[0] != device[0] or not identity[1] or not identity[2]
                or identity[3] != "active" or datetime.fromisoformat(identity[4]) <= datetime.now(timezone.utc)):
            raise PermissionError("verified active host identity required")
        raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        stamp = _stamp()
        old = db.execute("SELECT wireguard_identity,host_public_key,enrollment_binding,declaration,updated_at "
                         "FROM node_operational_metadata WHERE device=?", (node,)).fetchone()
        if old and old[:4] == (*identity[:3], raw):
            stamp = old[4]
        else:
            db.execute("""INSERT INTO node_operational_metadata VALUES (?,?,?,?,?,?)
                ON CONFLICT(device) DO UPDATE SET wireguard_identity=excluded.wireguard_identity,
                host_public_key=excluded.host_public_key,enrollment_binding=excluded.enrollment_binding,
                declaration=excluded.declaration,updated_at=excluded.updated_at""",
                (node, *identity[:3], raw, stamp))
    return _public_metadata({**data, "status": "owner-declared",
                             "source": "watchtower-owner-declaration", "updated_at": stamp})


def build(ledger=LEDGER, *, probe=False):
    """Rebuild from read-only enrollment tables; never infer reachability."""
    registry = snapshot_from_path(ledger)
    from .node_reachability import observe
    observations = observe(ledger) if probe else {}
    grants = _grants(ledger)
    metadata = _metadata_rows(ledger)
    result = []
    for row in registry["nodes"]:
        name = row.get("node")
        if not isinstance(name, str) or not NODE.fullmatch(name):
            continue
        if row.get("state") != "active":
            continue
        try:
            address = ipaddress.ip_interface(row["address"])
            if address.version != 4 or address.network.prefixlen != 32 or not address.ip.is_private:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        identity = row.get("host_identity") or {}
        bound_key, granted = grants.get(name, ("", False))
        eligible = bool(granted and _identity(row)
                        and identity.get("host_public_key") == bound_key)
        result.append({
            "node": name,
            "registered": True,
            "registration_state": "active",
            "identity_verified": _identity(row),
            "address": str(address.ip),  # private management address, not an execution target
            "reachable": observations.get(name, {}).get("reachable", "unknown"),
            "observed_at": observations.get(name, {}).get("observed_at"),
            "capabilities": ["inventory"],
            "execute_eligible": eligible,
            "operational_metadata": _project_metadata(row, metadata.get(name)),
            "execute_available": False,
        })
    return {"schema": 1, "source": "watchtower-enrollment-ledger",
            "generated_at": _stamp(), "nodes": sorted(result, key=lambda x: x["node"])}


def publish(data, path=SNAPSHOT):
    """Publish a root-owned immutable snapshot for the unprivileged gateway."""
    if os.geteuid() != 0:
        raise ValueError("inventory publication requires root")
    if path != SNAPSHOT:
        raise ValueError("only the canonical inventory destination is supported")
    parent = path.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o007 or info.st_mode & 0o020:
        raise ValueError("unsafe node inventory directory")
    if path.is_symlink():
        raise ValueError("unsafe node inventory link")
    group = grp.getgrnam(READER_GROUP).gr_gid
    encoded = (json.dumps(data, separators=(",", ":"), sort_keys=True) + "\n").encode()
    if len(encoded) > MAX_BYTES:
        raise ValueError("inventory exceeds size limit")
    fd, name = tempfile.mkstemp(prefix=".node-inventory-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), 0, group)
            os.fchmod(stream.fileno(), 0o640)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load(path=SNAPSHOT, *, require_owner=True):
    """Read the short-lived view; fail closed if stale or untrusted."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or info.st_size < 2:
        raise ValueError("unsafe node inventory")
    if require_owner and (info.st_uid != 0 or info.st_mode & 0o027):
        raise ValueError("untrusted node inventory permissions")
    with path.open("rb") as stream:
        data = json.loads(stream.read(MAX_BYTES + 1))
    if type(data) is not dict or data.get("schema") != 1 or data.get("source") != "watchtower-enrollment-ledger":
        raise ValueError("invalid node inventory schema")
    _age(data.get("generated_at"))
    nodes = data.get("nodes")
    if type(nodes) is not list or len(nodes) > 1000:
        raise ValueError("invalid node inventory list")
    seen = set()
    for row in nodes:
        if (type(row) is not dict or type(row.get("node")) is not str
                or not NODE.fullmatch(row["node"]) or row["node"] in seen
                or row.get("registration_state") != "active"
                or row.get("registered") is not True
                or type(row.get("identity_verified")) is not bool
                or row.get("reachable") not in ("unknown", "reachable")
                or (row.get("reachable") == "unknown" and row.get("observed_at") is not None)
                or (row.get("reachable") == "reachable" and not isinstance(row.get("observed_at"), str))
                or type(row.get("execute_eligible")) is not bool
                or row.get("execute_available") is not False):
            raise ValueError("invalid inventory node")
        seen.add(row["node"])
    return data


def require_execution(node, pinned):
    """Re-read the protected projection at admission and immediately before SSH.

    Enrollment alone grants nothing. Only the identity-bound eligibility
    published by the registry authorizes the existing installation account.
    """
    rows = [row for row in load()["nodes"] if row["node"] == node]
    if (len(rows) != 1 or node != pinned.node
            or rows[0].get("registered") is not True
            or rows[0].get("identity_verified") is not True
            or rows[0].get("execute_eligible") is not True
            or rows[0].get("reachable") != "reachable"
            or rows[0].get("address") != pinned.wireguard_address):
        raise PermissionError("current enrolled execution eligibility denied")


def public_nodes(path=SNAPSHOT, *, execution_enabled=False):
    """Remove management addresses and identifying host keys from MCP output."""
    data = load(path)
    return {
        "schema": data["schema"], "source": data["source"],
        "generated_at": data["generated_at"],
        "nodes": [
            {"node": row["node"], "registered": True,
             "identity_verified": row["identity_verified"],
             "reachable": row["reachable"], "observed_at": row["observed_at"],
             "capabilities": ["inventory"],
             "operational_metadata": _public_metadata(row.get("operational_metadata")) if row["identity_verified"] else _unknown_metadata(),
             # Eligibility is not proof of successful dispatch or result retrieval.
             "execution_health": "unverified",
             "execute_available": bool(execution_enabled and row["execute_eligible"]
                                       and row["identity_verified"] and row["reachable"] == "reachable")}
            for row in data["nodes"]
        ],
    }


def ansible_inventory(path=SNAPSHOT):
    """Dynamic inventory: identity only; never grants management permissions."""
    data = load(path)
    return {"_meta": {"hostvars": {
        row["node"]: {
            "gway_registered": True,
            "gway_identity_verified": row["identity_verified"],
            "gway_management_address": row["address"],
            "gway_reachability": row["reachable"],
            "gway_execute_available": False,
        } for row in data["nodes"]
    }}, "all": {"children": ["gway_enrolled"]},
            "gway_enrolled": {"hosts": [row["node"] for row in data["nodes"]]}}


def capabilities(node, path=SNAPSHOT, *, execution_enabled=False):
    if not isinstance(node, str) or not NODE.fullmatch(node):
        raise ValueError("invalid node")
    rows = public_nodes(path, execution_enabled=execution_enabled)["nodes"]
    found = next((row for row in rows if row["node"] == node), None)
    if found is None:
        raise ValueError("unregistered node")
    return {"node": node, "registered": found["registered"], "capabilities": ["inventory"],
            "identity_verified": found["identity_verified"], "observed_at": found.get("observed_at"),
            "execute_available": found["execute_available"], "limits": None,
            "execution_health": "unverified",
            "approval_required": False, "reachable": found["reachable"],
            "operational_metadata": found["operational_metadata"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Derived enrollment inventory")
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--publish", action="store_true")
    options.add_argument("--ansible", action="store_true")
    options.add_argument("--list", action="store_true")
    options.add_argument("--set-metadata", metavar="NODE")
    options.add_argument("--clear-metadata", metavar="NODE")
    parser.add_argument("--metadata-json", help="Reviewed non-secret JSON declaration")
    parser.add_argument("--host", default=None)
    args = parser.parse_args(argv)
    if args.set_metadata or args.clear_metadata:
        if args.host or bool(args.metadata_json) != bool(args.set_metadata):
            parser.error("set requires --metadata-json; clear takes only NODE")
        try:
            value = json.loads(args.metadata_json) if args.set_metadata else None
            if args.set_metadata and type(value) is not dict:
                raise ValueError("metadata object required")
            result = set_metadata(args.set_metadata or args.clear_metadata, value)
        except (OSError, ValueError, TypeError, sqlite3.Error, RecursionError):
            parser.exit(1, "gway-remote: operational metadata update rejected\\n")
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.metadata_json is not None:
        parser.error("--metadata-json requires --set-metadata")
    if args.publish:
        if args.host:
            parser.error("--host requires --ansible")
        publish(build(probe=True))
        return 0
    if args.ansible:
        data = ansible_inventory()
        if args.host:
            data = data["_meta"]["hostvars"].get(args.host, {})
    else:
        if args.host:
            parser.error("--host requires --ansible")
        data = public_nodes()
    print(json.dumps(data, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
