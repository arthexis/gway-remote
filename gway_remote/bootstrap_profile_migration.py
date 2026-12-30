"""Explicit, backed-up additive migration for #1361; never execute at startup."""
from __future__ import annotations
import argparse
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from .bootstrap_profiles import catalog_sql
from .enrollment_id_migration import _schema_state, _check_integrity, _statements

OLD = ('id','session_hash','invitation_id','device','expires_at','consumed_at','revoked_at','profile',
       'installer_revision','client_sha256','windows_public_key','runtime_verified_at','runtime_binding','transport_verified_at')
ADDED = ('selected_profile','implementation','install_enrollment_id','install_binding')
CATALOG = ('profile','implementation','platform','connectivity','recipe','enabled')


def schema_state(db):
    if _schema_state(db) != 'current':
        raise RuntimeError('apply reviewed enrollment ID migration first')
    session_cols = tuple(x[1] for x in db.execute('PRAGMA table_info(bootstrap_sessions)'))
    catalog_cols = tuple(x[1] for x in db.execute('PRAGMA table_info(bootstrap_profiles)'))
    if set(session_cols) == set(OLD) and not catalog_cols:
        return 'legacy'
    if set(session_cols) != set(OLD + ADDED) or catalog_cols != CATALOG:
        raise RuntimeError('unexpected bootstrap catalog schema')
    pk = [(x[1], x[5]) for x in db.execute('PRAGMA table_info(bootstrap_profiles)') if x[5]]
    if pk != [('profile',1),('implementation',2)]:
        raise RuntimeError('invalid bootstrap profile identity')
    return 'current'


def _historical_rows(db):
    # Fixed columns, no output, never print or export historical contents.
    return db.execute('SELECT '+','.join(OLD)+' FROM bootstrap_sessions ORDER BY id').fetchall()


def apply_in_transaction(db):
    """Apply 002 within an existing write transaction without committing it."""
    if not db.in_transaction or schema_state(db) != 'legacy':
        raise RuntimeError('002 requires a caller-held legacy catalog transaction')
    now = datetime.now(timezone.utc).isoformat()
    if db.execute('SELECT 1 FROM bootstrap_sessions WHERE consumed_at IS NULL AND revoked_at IS NULL AND expires_at>? LIMIT 1',(now,)).fetchone():
        raise RuntimeError('live bootstrap sessions; defer migration')
    if db.execute("SELECT 1 FROM provisioning_resets WHERE state='pending' LIMIT 1").fetchone() or db.execute("SELECT 1 FROM operations WHERE state NOT IN ('committed','rolled_back') LIMIT 1").fetchone():
        raise RuntimeError('pending enrollment lifecycle; defer migration')
    before = _historical_rows(db)
    for statement in _statements(catalog_sql()):
        # Catalog SQL includes the transaction for virgin ledgers;
        # this runner holds its own guard and integrity transaction.
        if statement.strip().upper() in ('COMMIT;', 'BEGIN IMMEDIATE;') or statement.rstrip().endswith('BEGIN IMMEDIATE;'):
            continue
        db.execute(statement)
    if schema_state(db) != 'current' or _historical_rows(db) != before:
        raise RuntimeError('bootstrap history preservation check failed')
    _check_integrity(db)


def migrate(path: Path, backup_dir: Path):
    if path.is_symlink() or not path.is_file() or backup_dir.is_symlink() or not backup_dir.is_dir():
        raise RuntimeError('unsafe or missing enrollment storage')
    with closing(sqlite3.connect(path,timeout=5,isolation_level=None)) as db:
        _check_integrity(db)
        if schema_state(db) == 'current':
            return 'already_current'
        version = db.execute('PRAGMA data_version').fetchone()[0]
        fd, backup = tempfile.mkstemp(prefix='enrollment-pre-002-',suffix='.sqlite3',dir=backup_dir)
        os.close(fd)
        with closing(sqlite3.connect(backup)) as saved:
            db.backup(saved)
            _check_integrity(saved)
            if schema_state(saved) != 'legacy':
                raise RuntimeError('backup schema mismatch')
        db.execute('BEGIN IMMEDIATE')
        try:
            if version != db.execute('PRAGMA data_version').fetchone()[0] or schema_state(db) != 'legacy':
                raise RuntimeError('enrollment changed during backup')
            apply_in_transaction(db)
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
    return 'migrated'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger',type=Path,required=True)
    parser.add_argument('--backup-dir',type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--apply',action='store_true')
    mode.add_argument('--check',action='store_true')
    args=parser.parse_args(argv)
    if args.check:
        if args.ledger.is_symlink() or not args.ledger.is_file():
            raise RuntimeError('unsafe or missing enrollment ledger')
        with closing(sqlite3.connect(args.ledger.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            print(schema_state(db))
    else:
        if args.backup_dir is None:
            parser.error('--backup-dir required for --apply')
        print(migrate(args.ledger,args.backup_dir))


if __name__ == '__main__':
    main()
