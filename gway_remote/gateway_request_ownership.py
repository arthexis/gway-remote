"""Commit gateway ID ownership alongside claims from all three admission routes."""
import json

from .mcp_health_probe_contract import NODE as PROBE_NODE
from .periodic_health_contract import RETENTION, request_id as periodic_id, slot_for


def ensure_probe_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS health_probe_requests (
        request_id TEXT PRIMARY KEY, principal TEXT NOT NULL, host_key TEXT NOT NULL,
        created INTEGER NOT NULL, status TEXT NOT NULL,
        nonce_match INTEGER NOT NULL DEFAULT 0, failure_stage TEXT
    )""")


def migrate(db):
    ensure_probe_table(db)
    db.execute("""CREATE TABLE IF NOT EXISTS gateway_request_id_ownership (
        request_id TEXT PRIMARY KEY NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('ordinary','periodic','probe')),
        node TEXT NOT NULL,
        principal TEXT,
        retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1) AND (retired=0 OR kind='periodic'))
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS gateway_request_owner_no_replace
        BEFORE INSERT ON gateway_request_id_ownership
        WHEN EXISTS (SELECT 1 FROM gateway_request_id_ownership WHERE request_id=NEW.request_id)
        BEGIN SELECT RAISE(ABORT, 'gateway request ID already owned'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS gateway_request_owner_no_delete
        BEFORE DELETE ON gateway_request_id_ownership
        BEGIN SELECT RAISE(ABORT, 'gateway request ownership is permanent'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS gateway_request_owner_no_update
        BEFORE UPDATE ON gateway_request_id_ownership
        WHEN NEW.request_id IS NOT OLD.request_id OR NEW.kind IS NOT OLD.kind
          OR NEW.node IS NOT OLD.node OR NEW.principal IS NOT OLD.principal
          OR OLD.kind <> 'periodic' OR OLD.retired <> 0 OR NEW.retired <> 1
          OR EXISTS (SELECT 1 FROM periodic_health_receipts WHERE request_id=OLD.request_id)
          OR EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'gateway request ownership is permanent'); END""")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS periodic_record_retirement
        AFTER DELETE ON periodic_health_receipts
        BEGIN
            SELECT CASE WHEN NOT EXISTS (
                SELECT 1 FROM periodic_health_clock WHERE slot-OLD.slot>{RETENTION}
            ) THEN RAISE(ABORT, 'periodic receipt inside retention') END;
            UPDATE gateway_request_id_ownership SET retired=1
            WHERE request_id=OLD.request_id AND kind='periodic' AND node=OLD.node;
            SELECT CASE WHEN changes()<>1 THEN RAISE(ABORT, 'periodic ownership missing') END;
        END""")

    sources = """WITH sources(request_id,kind,node,principal) AS (
        SELECT request_id,'ordinary',node,principal FROM requests
        UNION ALL SELECT request_id,'periodic',node,NULL FROM periodic_health_receipts
        UNION ALL SELECT request_id,'probe',?,principal FROM health_probe_requests
    )"""
    if db.execute(sources + """
        SELECT 1 FROM sources JOIN gateway_request_id_ownership AS owner USING(request_id)
        WHERE owner.kind IS NOT sources.kind OR owner.node IS NOT sources.node
           OR owner.principal IS NOT sources.principal OR owner.retired <> 0 LIMIT 1
    """, (PROBE_NODE,)).fetchone():
        raise RuntimeError("gateway request ownership conflicts with history")
    # If two historical tables claim a new ID the ownership trigger aborts
    # this statement, and ensure_schema rolls back the entire migration.
    db.execute(sources + """
        INSERT INTO gateway_request_id_ownership(request_id,kind,node,principal)
        SELECT request_id,kind,node,principal FROM sources
        WHERE request_id NOT IN (SELECT request_id FROM gateway_request_id_ownership)
    """, (PROBE_NODE,))

    for table, kind, node, principal in (
        ("requests", "ordinary", "NEW.node", "NEW.principal"),
        ("periodic_health_receipts", "periodic", "NEW.node", "NULL"),
        ("health_probe_requests", "probe", f"'{PROBE_NODE}'", "NEW.principal"),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_record_gateway_owner
            AFTER INSERT ON {table}
            BEGIN
                INSERT INTO gateway_request_id_ownership(request_id,kind,node,principal) VALUES (NEW.request_id,'{kind}',{node},{principal});
            END""")

    db.execute("""CREATE TRIGGER IF NOT EXISTS health_probe_admission_closed
        BEFORE INSERT ON health_probe_requests
        WHEN EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'gateway health admission closed'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS periodic_history_retention_closed
        BEFORE DELETE ON periodic_health_receipts
        WHEN EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'gateway health admission closed'); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS gateway_periodic_inventory (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), nodes TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS gateway_periodic_legacy_boundary (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), first_possible_retained_slot INTEGER
    )""")
    if not db.execute("SELECT 1 FROM gateway_periodic_legacy_boundary").fetchone():
        db.execute("""CREATE TABLE IF NOT EXISTS periodic_health_clock (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), slot INTEGER NOT NULL
        )""")
        db.execute("""INSERT INTO gateway_periodic_legacy_boundary
            VALUES (1,(SELECT max(0,slot-?) FROM periodic_health_clock WHERE singleton=1))""",
                   (RETENTION,))
    db.execute("""CREATE TABLE IF NOT EXISTS request_cutover_fence (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS request_cutover_target (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        writer_id TEXT NOT NULL CHECK(length(writer_id)=32),
        pilot TEXT NOT NULL CHECK(length(pilot) BETWEEN 1 AND 63)
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_cutover_target_requires_hold
        BEFORE INSERT ON request_cutover_target
        WHEN NOT EXISTS (SELECT 1 FROM request_cutover_fence)
        BEGIN SELECT RAISE(ABORT, 'gateway cutover hold required'); END""")
    for table in ("gateway_periodic_inventory", "gateway_periodic_legacy_boundary",
                  "request_cutover_fence", "request_cutover_target"):
        for operation in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, 'gateway cutover evidence is permanent'); END""")
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_replace
            BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table})
            BEGIN SELECT RAISE(ABORT, 'gateway cutover evidence is permanent'); END""")
    for operation in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS request_cutover_hold_{operation.lower()}
            BEFORE {operation} ON request_admission_gate
            WHEN EXISTS (SELECT 1 FROM request_cutover_fence)
            BEGIN SELECT RAISE(ABORT, 'verified gateway cutover required'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_cutover_hold_replace
        BEFORE INSERT ON request_admission_gate
        WHEN EXISTS (SELECT 1 FROM request_cutover_fence)
        BEGIN SELECT RAISE(ABORT, 'verified gateway cutover required'); END""")


def owner_kind(db, request_id):
    row = db.execute("SELECT kind FROM gateway_request_id_ownership WHERE request_id=?",
                     (request_id,)).fetchone()
    return row[0] if row else None


def canonical_periodic_nodes(nodes):
    ordered = tuple(sorted(nodes))
    if not 1 <= len(ordered) <= 32 or len(set(ordered)) != len(ordered):
        raise ValueError("invalid gateway periodic inventory")
    for node in ordered:
        periodic_id(node, 0)
    return ordered


def periodic_nodes(db):
    row = db.execute("SELECT nodes FROM gateway_periodic_inventory WHERE singleton=1").fetchone()
    if row is None:
        return None
    saved = json.loads(row[0])
    nodes = canonical_periodic_nodes(saved)
    if tuple(saved) != nodes:
        raise RuntimeError("invalid persisted gateway periodic inventory")
    return nodes


def seal_periodic_inventory(db, expected):
    saved = periodic_nodes(db)
    if saved is None:
        for rid, in db.execute("""SELECT request_id FROM gateway_request_id_ownership
                                  WHERE kind IN ('ordinary','probe')"""):
            if any(slot_for(node, rid) is not None for node in expected):
                raise RuntimeError("historical request conflicts with periodic inventory")
        db.execute("INSERT INTO gateway_periodic_inventory VALUES (1,?)",
                   (json.dumps(expected, separators=(",", ":")),))
    elif saved != expected:
        raise RuntimeError("gateway periodic inventory changed; verified cutover required")


def is_scoped_periodic_id(db, rid):
    return any(slot_for(node, rid) is not None for node in periodic_nodes(db) or ())
