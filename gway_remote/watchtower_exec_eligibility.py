"""Root-only grant/revoke of execution eligibility in the authoritative enrollment DB.

Eligibility never authorizes a command by itself. The gateway additionally requires
an attested enrolled node, pinned SSH transport, execute bearer and one-use approval.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3

from .node_inspection import snapshot_from_path
from .node_registry_inventory import LEDGER, SNAPSHOT, build, publish

DDL = """CREATE TABLE IF NOT EXISTS execution_eligibility (
    device TEXT PRIMARY KEY REFERENCES devices(device),
    host_public_key TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
)"""


def set_eligibility(node, enabled, *, ledger=LEDGER, operator="root", expected_host_key=None, expected_session=None):
    if os.geteuid() != 0:
        raise PermissionError("Watchtower execution eligibility requires root")
    from .node_registry_inventory import NODE, _stamp
    if not isinstance(node, str) or not NODE.fullmatch(node):
        raise ValueError("invalid node")
    if type(enabled) is not bool:
        raise ValueError("invalid eligibility")
    path = Path(ledger)
    if path.is_symlink() or not path.is_file():
        raise PermissionError("unsafe enrollment ledger")
    with sqlite3.connect(path, timeout=15) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(DDL)
        device = db.execute("SELECT state FROM devices WHERE device=?", (node,)).fetchone()
        if device is None or device[0] != "active":
            raise PermissionError("node must be actively enrolled")
        identity = db.execute(
            "SELECT host_public_key, state, valid_until FROM host_identities WHERE device=?",
            (node,)).fetchone()
        if enabled:
            from datetime import datetime, timezone
            if not identity or identity[1] != "active" or datetime.fromisoformat(identity[2]) <= datetime.now(timezone.utc):
                raise PermissionError("verified active host identity required")
        host_key = identity[0] if identity else ""
        if expected_host_key is not None and host_key != expected_host_key:
            raise PermissionError("attested host identity changed")
        if expected_session is not None:
            # Verify the original fresh enrollment, not merely a reused host key,
            # in the same write transaction as eligibility.
            if not enabled or expected_host_key is None:
                raise ValueError("session grant requires exact host key")
            bound = db.execute("""
                SELECT 1 FROM satellite_bootstrap_plans p
                JOIN bootstrap_sessions s ON s.id=p.session_id
                JOIN invitations i ON i.id=s.invitation_id
                JOIN devices d ON d.device=s.device
                JOIN operations o ON o.id=d.operation_id
                JOIN host_identities h ON h.device=d.device
                WHERE s.id=? AND s.device=? AND s.consumed_at IS NOT NULL
                AND s.revoked_at IS NULL AND i.revoked_at IS NULL
                AND i.consumed_at IS NOT NULL AND d.state='active'
                AND o.state='committed' AND o.token_hash=i.token_hash
                AND o.device=d.device AND o.public_key=d.public_key AND o.address=d.address
                AND h.state='active' AND h.operation_id=d.operation_id
                AND h.wireguard_identity=d.public_key AND h.host_public_key=?
                """, (expected_session,node,expected_host_key)).fetchone()
            if bound is None:
                raise PermissionError("satellite enrollment binding changed")
        db.execute("""INSERT INTO execution_eligibility
            (device,host_public_key,enabled,updated_at,updated_by) VALUES(?,?,?,?,?)
            ON CONFLICT(device) DO UPDATE SET host_public_key=excluded.host_public_key,
              enabled=excluded.enabled,updated_at=excluded.updated_at,updated_by=excluded.updated_by""",
            (node,host_key,int(enabled),_stamp(),operator))
    return {"node":node,"eligible":enabled}


def run_action(action, node):
    """Shared CLI entrypoint; never exposed through MCP."""
    if os.geteuid() != 0:
        raise PermissionError("root required")
    if action not in ("grant", "revoke", "status"):
        raise ValueError("invalid execution eligibility action")
    from .node_registry_inventory import NODE
    if not isinstance(node, str) or not NODE.fullmatch(node):
        raise ValueError("invalid enrolled node name")
    if action == "status":
        rows = build()["nodes"]
        result = next((row for row in rows if row["node"] == node), None)
        if result is None:
            raise ValueError("node not actively enrolled")
        return {"node": node, "eligible": result["execute_eligible"]}
    result = set_eligibility(node, action == "grant")
    publish(build(probe=True))
    return result


def main(argv=None):
    p=argparse.ArgumentParser(description="Root-only central execution eligibility")
    p.add_argument("action",choices=("grant","revoke","status"))
    p.add_argument("node")
    args=p.parse_args(argv)
    print(json.dumps(run_action(args.action, args.node), sort_keys=True))


if __name__=="__main__":
    main()
