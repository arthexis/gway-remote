"""Durable SQLite schema fast path for the two execution ledgers.

A schema cookie is an invalidation hint, not an authorization mechanism.
On a new/migrated/replaced database, or any DDL change, run the existing
idempotent DDL under one write transaction. Never cache a connection,
job state, admission decision, or receipt in memory.
"""
import sqlite3


def ensure_schema(db, namespace, revision, migrate):
    # The marker is private to each ledger; do not claim SQLite user_version
    # (other existing subsystems may use the same database).
    def current():
        try:
            # One SQLite statement, one snapshot of the marker and cookie.
            row = db.execute(
                "SELECT 1 FROM gway_exec_schema_stamp,pragma_schema_version "
                "WHERE namespace=? AND revision=? AND cookie=schema_version",
                (namespace, revision)).fetchone()
        except sqlite3.OperationalError as exc:
            if str(exc) != "no such table: gway_exec_schema_stamp":
                raise
            return False
        return row is not None

    if current():
        return
    # Serializes concurrent first opens and makes all schema/trigger additions
    # and the completion marker atomic, including interrupted migrations.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if current():
            return
        migrate(db)
        db.execute("""CREATE TABLE IF NOT EXISTS gway_exec_schema_stamp (
            namespace TEXT PRIMARY KEY, revision INTEGER NOT NULL, cookie INTEGER NOT NULL
        )""")
        cookie = db.execute("PRAGMA schema_version").fetchone()[0]
        db.execute("INSERT OR REPLACE INTO gway_exec_schema_stamp VALUES (?,?,?)",
                   (namespace, revision, cookie))
