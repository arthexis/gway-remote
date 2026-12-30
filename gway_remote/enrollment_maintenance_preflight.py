"""Explicit release maintenance for 001 and 002; never called by service startup."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from . import bootstrap_profile_migration as profiles
from . import enrollment_id_migration as identity
from .bootstrap_profiles import IMPLEMENTED

LEDGER = Path("/var/lib/gway-remote/watchtower/ledger.sqlite3")
BACKUPS = Path("/var/backups/gway-remote-watchtower/enrollment")
INSTALLED = Path("/opt/gway-remote-watchtower/gway_remote")
SOURCE = Path(__file__).resolve().parent
FENCE = Path("/etc/systemd/system/gway-remote-watchtower-enroll.service.d/90-enrollment-maintenance.conf")
FENCE_CONTENT = ("[Unit]\nConditionPathExists=!" + str(FENCE) + "\n").encode()



def _catalog_check(db):
    # Ensure the reviewed catalog is present, not merely a table of the right shape.
    # Operators may disable a combination, but cannot redefine its recipe.
    rows = {(p, i): (platform, network, recipe, enabled)
            for p, i, platform, network, recipe, enabled in db.execute(
                "SELECT profile,implementation,platform,connectivity,recipe,enabled FROM bootstrap_profiles")}
    if any(key not in rows or rows[key][:3] != expected
           for key, expected in IMPLEMENTED.items()):
        raise RuntimeError("missing or incorrect implemented bootstrap catalog")
    if any(enabled and (key not in IMPLEMENTED or (platform, network, recipe) != IMPLEMENTED[key])
           for key, (platform, network, recipe, enabled) in rows.items()):
        raise RuntimeError("unexpected enabled bootstrap catalog entry")


def disposition(db):
    """Schema-only status, including integrity; never return session/device records."""
    identity._check_integrity(db)
    if identity._schema_state(db) == "current":
        if profiles.schema_state(db) == "current":
            _catalog_check(db)
            return "current"
        raise RuntimeError("partial migration; operator review required")
    columns = {row[1] for row in db.execute("PRAGMA table_info(bootstrap_sessions)")}
    if columns != set(profiles.OLD) or db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='bootstrap_profiles' LIMIT 1"
    ).fetchone():
        raise RuntimeError("unexpected bootstrap catalog schema; operator review required")
    return "legacy"


def ready(db, now):
    state = disposition(db)
    if db.execute(
        "SELECT 1 FROM bootstrap_sessions WHERE consumed_at IS NULL "
        "AND revoked_at IS NULL AND expires_at>? LIMIT 1", (now,)
    ).fetchone():
        raise RuntimeError("live bootstrap sessions; defer migration")
    if (db.execute("SELECT 1 FROM provisioning_resets WHERE state='pending' LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM operations WHERE state NOT IN "
                          "('committed','rolled_back') LIMIT 1").fetchone()):
        raise RuntimeError("pending enrollment lifecycle; defer migration")
    return state


def now():
    return datetime.now(timezone.utc).isoformat()


def migrate_release(path, backup_dir):
    """Both independent SQL migrations share one write transaction on this ledger.

    The original verified backup precedes the transaction; data_version closes
    the backup-to-lock race. A failing 002 rolls back 001 as well. No staged
    replacement of the live database and no destructive restore are needed.
    """
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        if ready(db, now()) == "current":
            return "already_current"
        version = db.execute("PRAGMA data_version").fetchone()[0]
        fd, backup = tempfile.mkstemp(prefix="enrollment-pre-001-002-", suffix=".sqlite3", dir=backup_dir)
        os.close(fd)
        with closing(sqlite3.connect(backup)) as saved:
            db.backup(saved)
            if ready(saved, now()) != "legacy":
                raise RuntimeError("backup schema mismatch")
        # Ensure the verified recovery point survives abrupt power loss too.
        with open(backup, "rb") as saved_file:
            os.fsync(saved_file.fileno())
        _sync_dir(backup_dir)
        db.execute("BEGIN IMMEDIATE")
        try:
            if version != db.execute("PRAGMA data_version").fetchone()[0] or ready(db, now()) != "legacy":
                raise RuntimeError("enrollment changed during backup")
            identity.apply_in_transaction(db, identity.SQL.read_text(encoding="utf-8"))
            profiles.apply_in_transaction(db)
            if disposition(db) != "current":
                raise RuntimeError("target release schema mismatch")
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.execute("PRAGMA foreign_keys=ON")
    return "migrated"


def verify_installed(source, installed, owner=0):
    """Compare exact reviewed package contents before starting the stopped owner."""
    def inventory(root, installed_tree=False):
        if root.resolve(strict=True) != root or not root.is_dir():
            raise RuntimeError("unexpected enrollment package root")
        def protected(path):
            info = path.stat()
            if info.st_uid != owner or info.st_mode & 0o022:
                raise RuntimeError("unprotected installed enrollment package entry")
        if installed_tree:
            protected(root)
        files = {}
        for path in root.rglob("*"):
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts or path.suffix == ".pyc":
                continue
            if path.is_symlink():
                raise RuntimeError("unexpected enrollment package symlink")
            if installed_tree:
                protected(path)
            if path.is_file():
                files[relative] = path
            elif not path.is_dir():
                raise RuntimeError("unexpected enrollment package entry")
        return files
    expected, actual = inventory(source), inventory(installed, installed_tree=True)
    if not expected or expected.keys() != actual.keys():
        raise RuntimeError("installed enrollment package inventory differs from reviewed checkout")
    for relative, target in actual.items():
        info = target.stat()
        if info.st_uid != owner or info.st_mode & 0o022 or target.read_bytes() != expected[relative].read_bytes():
            raise RuntimeError("installed enrollment package differs from reviewed checkout")


def _fence_parent(path, owner):
    parent = path.parent
    info = parent.lstat()
    if (parent.resolve(strict=True) != parent or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != owner or info.st_mode & 0o022):
        raise RuntimeError("unprotected enrollment service drop-in directory")


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_fence(path=FENCE, owner=0):
    _fence_parent(path, owner)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
            or stat.S_IMODE(info.st_mode) != 0o600 or path.read_bytes() != FENCE_CONTENT):
        raise RuntimeError("unexpected enrollment maintenance fence")


def arm_fence(path=FENCE, owner=0):
    """Persist a self-blocking systemd condition before touching the ledger.

    A reboot after the migration commit must not start the previous owner.
    Link a fully written file without replacing any pre-existing fence.
    """
    _fence_parent(path, owner)
    fd, temporary = tempfile.mkstemp(prefix=".enrollment-maintenance-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(FENCE_CONTENT)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
        _sync_dir(path.parent)
    finally:
        os.unlink(temporary)
    verify_fence(path, owner)


def release_fence(path=FENCE, owner=0):
    verify_fence(path, owner)
    path.unlink()
    _sync_dir(path.parent)


def protected_storage():
    for path, kind, mode in (
        (LEDGER, stat.S_ISREG, 0o600), (BACKUPS, stat.S_ISDIR, 0o700)
    ):
        info = path.lstat()
        if (path.resolve(strict=True) != path or not kind(info.st_mode)
                or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != mode):
            raise RuntimeError("unexpected protected enrollment storage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "disposition", "apply", "verify-installed", "arm-fence", "verify-fence", "release-fence"), nargs="?", default="check")
    mode = parser.parse_args().mode
    if mode == "verify-installed":
        verify_installed(SOURCE, INSTALLED)
        launcher = Path("/usr/local/sbin/gway-remote-watchtower")
        expected = ("#!/bin/sh\nexport PYTHONPATH='/opt/gway-remote-watchtower'\n"
                    'exec /usr/bin/python3 -m gway_remote "$@"\n')
        info = launcher.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or launcher.read_text() != expected):
            raise RuntimeError("unexpected enrollment owner launcher")
        print("verified")
        return
    if mode in ("arm-fence", "verify-fence", "release-fence"):
        {"arm-fence": arm_fence, "verify-fence": verify_fence, "release-fence": release_fence}[mode]()
        print("verified")
        return
    protected_storage()
    if mode == "apply":
        verify_fence()
        import subprocess
        service = subprocess.run(["systemctl", "is-active", "gway-remote-watchtower-enroll.service"],
                                 capture_output=True, text=True, check=False)
        if service.stdout.strip() != "inactive":
            raise RuntimeError("enrollment owner must be inactive")
        print(migrate_release(LEDGER, BACKUPS))
        return
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        print(ready(db, now()) if mode == "check" else disposition(db))


if __name__ == "__main__":
    main()
