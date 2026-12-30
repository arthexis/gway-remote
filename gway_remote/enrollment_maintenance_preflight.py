"""Read-only preflight for the explicitly approved 001 then 002 maintenance."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import stat

from .bootstrap_profile_migration import OLD, schema_state
from .enrollment_id_migration import _check_integrity, _schema_state

LEDGER = Path("/var/lib/gway-remote/watchtower/ledger.sqlite3")
BACKUPS = Path("/var/backups/gway-remote-watchtower/enrollment")


def ready(db, now):
    """Report only schema disposition; never return session/device records."""
    _check_integrity(db)
    identity = _schema_state(db)
    if identity == "current":
        if schema_state(db) == "current":
            return "current"
        raise RuntimeError("partial migration; operator review required")
    columns = {row[1] for row in db.execute("PRAGMA table_info(bootstrap_sessions)")}
    if columns != set(OLD) or db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='bootstrap_profiles' LIMIT 1"
    ).fetchone():
        raise RuntimeError("unexpected bootstrap catalog schema; operator review required")
    if db.execute(
        "SELECT 1 FROM bootstrap_sessions WHERE consumed_at IS NULL "
        "AND revoked_at IS NULL AND expires_at>? LIMIT 1", (now,)
    ).fetchone():
        raise RuntimeError("live bootstrap sessions; defer migration")
    if (db.execute("SELECT 1 FROM provisioning_resets WHERE state='pending' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM operations WHERE state NOT IN "
                          "('committed','rolled_back') LIMIT 1").fetchone()):
        raise RuntimeError("pending enrollment lifecycle; defer migration")
    return "legacy"


def main():
    # Same protected existing paths required by both reviewed Ansible plays.
    for path, kind, mode in (
        (LEDGER, stat.S_ISREG, 0o600), (BACKUPS, stat.S_ISDIR, 0o700)
    ):
        info = path.lstat()
        if (path.resolve(strict=True) != path or not kind(info.st_mode)
                or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != mode):
            raise RuntimeError("unexpected protected enrollment storage")
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        print(ready(db, datetime.now(timezone.utc).isoformat()))


if __name__ == "__main__":
    main()
