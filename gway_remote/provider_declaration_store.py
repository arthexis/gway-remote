"""SQLite-backed *declaration* catalog for isolated lifecycle exercises.

This module persists inert metadata through a caller-supplied SQLite
connection. It has no production path, execution handles, transport
arguments, authorization or runtime-discovery integration.
"""
from contextlib import contextmanager
import json
import time
from pathlib import Path
import sqlite3
import stat

from .provider_manifest import SOURCE, parse_manifest


SCHEMA = """
CREATE TABLE providers (
    provider_id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);
CREATE TABLE provider_revisions (
    provider_id INTEGER NOT NULL REFERENCES providers(provider_id),
    revision_id TEXT NOT NULL,
    manifest_digest TEXT NOT NULL,
    manifest_version INTEGER NOT NULL,
    observed_at INTEGER NOT NULL,
    PRIMARY KEY (provider_id, revision_id)
);
CREATE TABLE provider_tools (
    provider_id INTEGER NOT NULL,
    revision_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    description TEXT NOT NULL,
    input_schema TEXT NOT NULL,
    output_schema TEXT,
    declared_scope TEXT NOT NULL CHECK (declared_scope IN ('read', 'execute')),
    annotations TEXT NOT NULL,
    PRIMARY KEY (provider_id, revision_id, tool_name),
    FOREIGN KEY (provider_id, revision_id)
        REFERENCES provider_revisions(provider_id, revision_id)
);
CREATE TABLE provider_events (
    provider_id INTEGER NOT NULL REFERENCES providers(provider_id),
    event_sequence INTEGER NOT NULL,
    revision_id TEXT,
    action TEXT NOT NULL CHECK (action IN ('alta', 'baja')),
    manifest_digest TEXT,
    observed_at INTEGER NOT NULL,
    tool_snapshot TEXT,
    PRIMARY KEY (provider_id, event_sequence),
    FOREIGN KEY (provider_id, revision_id)
        REFERENCES provider_revisions(provider_id, revision_id),
    CHECK ((action='alta' AND revision_id IS NOT NULL AND manifest_digest IS NOT NULL AND tool_snapshot IS NOT NULL)
        OR (action='baja' AND revision_id IS NULL AND manifest_digest IS NULL AND tool_snapshot IS NULL))
);
CREATE VIEW current_providers AS
    SELECT p.provider_id, p.source_id, e.revision_id, e.manifest_digest, e.event_sequence
      FROM providers p JOIN provider_events e USING (provider_id)
     WHERE e.action='alta' AND e.event_sequence=(
         SELECT MAX(event_sequence) FROM provider_events WHERE provider_id=p.provider_id
     );
CREATE VIEW current_provider_tools AS
    SELECT c.source_id, t.revision_id, t.tool_name, t.description,
           t.input_schema, t.output_schema, t.declared_scope, t.annotations
      FROM current_providers c JOIN provider_tools t
        ON c.provider_id=t.provider_id AND c.revision_id=t.revision_id;
"""


def initialize_fixture(db):
    """Create a fresh, isolated catalog; never upgrade an existing runtime DB."""
    if db.in_transaction or db.execute(
        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone():
        raise ValueError("fresh fixture database required")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")


@contextmanager
def _transaction(db):
    if db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ValueError("independent catalog transaction required")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _event(db, provider_id, revision, action, digest, snapshot=None):
    db.execute(
        """INSERT INTO provider_events
           SELECT ?, COALESCE(MAX(event_sequence), 0)+1, ?, ?, ?, ?, ?
             FROM provider_events WHERE provider_id=?""",
        (provider_id, revision, action, digest, int(time.time()), snapshot, provider_id),
    )
    return db.execute("SELECT MAX(event_sequence) FROM provider_events WHERE provider_id=?", (provider_id,)).fetchone()[0]


def register_declaration(db, raw):
    """Upsert a revision's inert metadata and record its declaration event."""
    row, summary = parse_manifest(raw)
    if "revision" not in row:
        raise ValueError("revision required")
    source, revision, digest = row["source_id"], row["revision"], summary["manifest_sha256"]
    with _transaction(db):
        db.execute("INSERT INTO providers(source_id,created_at) VALUES (?,?) ON CONFLICT DO NOTHING", (source, int(time.time())))
        provider_id = db.execute("SELECT provider_id FROM providers WHERE source_id=?", (source,)).fetchone()[0]
        current = db.execute(
            "SELECT revision_id,manifest_digest,event_sequence FROM current_providers WHERE provider_id=?", (provider_id,)
        ).fetchone()
        updated = db.execute(
            """INSERT INTO provider_revisions VALUES (?,?,?,?,?)
               ON CONFLICT(provider_id,revision_id) DO UPDATE SET
               manifest_digest=excluded.manifest_digest, manifest_version=excluded.manifest_version, observed_at=excluded.observed_at
               WHERE manifest_digest<>excluded.manifest_digest""",
            (provider_id, revision, digest, row["schema_version"], int(time.time())),
        ).rowcount
        if updated:
            db.execute("DELETE FROM provider_tools WHERE provider_id=? AND revision_id=?", (provider_id, revision))
            for tool in row["tools"]:
                annotations = tool.get("annotations", {})
                scope = "read" if annotations.get("readOnlyHint") and not annotations.get("destructiveHint") else "execute"
                db.execute("INSERT INTO provider_tools VALUES (?,?,?,?,?,?,?,?)",
                           (provider_id, revision, tool["name"], tool["description"],
                            json.dumps(tool["inputSchema"], sort_keys=True),
                            json.dumps(tool["outputSchema"], sort_keys=True) if "outputSchema" in tool else None,
                            scope, json.dumps(annotations, sort_keys=True)))
        if not updated and current is not None and tuple(current[:2]) == (revision, digest):
            changed = False
            event_sequence = current[2]
        else:
            snapshot = json.dumps(sorted(row["tools"], key=lambda tool: tool["name"]), sort_keys=True)
            event_sequence = _event(db, provider_id, revision, "alta", digest, snapshot)
            changed = True
    return {"source_id": source, "revision": revision, "declaration_changed": changed,
            "event_sequence": event_sequence,
            "runtime_registered": False, "authority_changed": False}


def unregister_declaration(db, source_id, *, expected_event=None):
    """Withdraw metadata; stale automatic cleanup cannot withdraw newer events."""
    if not isinstance(source_id, str) or not SOURCE.fullmatch(source_id):
        raise ValueError("invalid source")
    if expected_event is not None and (type(expected_event) is not int or expected_event < 1):
        raise ValueError("invalid event sequence")
    with _transaction(db):
        row = db.execute("SELECT provider_id,event_sequence FROM current_providers WHERE source_id=?", (source_id,)).fetchone()
        if row is None:
            status, sequence = "absent", None
        elif expected_event is not None and expected_event != row[1]:
            status, sequence = "stale", row[1]
        else:
            sequence = _event(db, row[0], None, "baja", None)
            status = "withdrawn"
    return {"source_id": source_id, "declaration_changed": status == "withdrawn",
            "status": status, "event_sequence": sequence,
            "runtime_registered": False, "authority_changed": False}


def list_declarations(db):
    """List each current declared provider, including those with no tools."""
    rows = db.execute(
        """SELECT c.source_id,c.revision_id,c.event_sequence,t.tool_name,t.declared_scope
           FROM current_providers c LEFT JOIN current_provider_tools t
             ON t.source_id=c.source_id AND t.revision_id=c.revision_id
           ORDER BY c.source_id,t.tool_name"""
    ).fetchall()
    result = {}
    for source, revision, event, tool, scope in rows:
        provider = result.setdefault(source, {"source_id": source, "revision": revision,
                                             "event_sequence": event, "tools": [],
                                             "runtime_registered": False})
        if tool is not None:
            provider["tools"].append({"tool_name": tool, "declared_scope": scope})
    return tuple(result.values())


@contextmanager
def open_declaration_fixture(path, *, read_only):
    """Open a pre-created standalone metadata fixture, never the runtime registry."""
    candidate = Path(path).absolute()
    if candidate.resolve(strict=True) != candidate:
        raise ValueError("unsafe declaration database")
    info = candidate.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
            or any(Path(str(candidate) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("unsafe declaration database")
    uri = candidate.as_uri() + ("?mode=ro" if read_only else "?mode=rw")
    db = sqlite3.connect(uri, uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if read_only:
            db.execute("PRAGMA query_only=ON")
        expected = sqlite3.connect(":memory:")
        try:
            initialize_fixture(expected)
            schema_query = """SELECT type,name,sql FROM sqlite_master
                              WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
            if db.execute(schema_query).fetchall() != expected.execute(schema_query).fetchall():
                raise ValueError("not an isolated declaration catalog")
        finally:
            expected.close()
        yield db
    finally:
        db.close()


def compare_installed_declarations(declarations, installed):
    """Read-only coverage comparison; never grant routes or verify invocation."""
    declared = {}
    for row in declarations:
        key = row["source_id"]
        if key in declared:
            raise ValueError("ambiguous declaration catalog")
        declared[key] = row
    protected = {}
    for row in installed:
        key = row["source_id"]
        if key in protected or row["registered"] is not True or type(row["enabled"]) is not bool:
            raise ValueError("ambiguous installed registration")
        protected[key] = row
    result = []
    for source in sorted(declared.keys() | protected.keys()):
        local, active = declared.get(source), protected.get(source)
        if local is None:
            status = "installed_only"
        elif active is None:
            status = "declaration_only"
        elif not active["enabled"]:
            status = "installed_disabled"
        elif local["revision"] != active["revision"]:
            status = "revision_mismatch"
        else:
            status = "same_declared_revision"
        result.append({"source_id": source, "status": status,
                       "declaration_revision": local["revision"] if local else None,
                       "installed_revision": active["revision"] if active else None})
    return {"providers": result, "same_revision_count": sum(
                item["status"] == "same_declared_revision" for item in result),
            "runtime_catalog_verification": "not_checked", "authority_changed": False}
