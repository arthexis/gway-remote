"""Explicit one-time schema migration for #1359; not called by service startup."""
from __future__ import annotations

import argparse
from contextlib import closing
import os
import re
from pathlib import Path
import sqlite3
import tempfile

SQL = Path(__file__).with_name('migrations') / '001_enrollment_record_id.sql'

# Exact reviewed source definitions. A reconstruction must not discard an
# unrecognized inline CHECK, UNIQUE, default, or foreign-key constraint.
LEGACY_DDL = {
    'devices': """CREATE TABLE devices (
        device TEXT PRIMARY KEY,
        public_key TEXT NOT NULL UNIQUE,
        address TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
        operation_id TEXT NOT NULL
    )""",
    'host_identities': """CREATE TABLE host_identities (
        device TEXT PRIMARY KEY REFERENCES devices(device),
        operation_id TEXT NOT NULL UNIQUE,
        wireguard_identity TEXT NOT NULL,
        host_public_key TEXT NOT NULL,
        enrollment_binding TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
        created_at TEXT NOT NULL,
        valid_until TEXT NOT NULL
    )""",
    'execution_eligibility': """CREATE TABLE execution_eligibility (
        device TEXT PRIMARY KEY REFERENCES devices(device),
        host_public_key TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL
    )""",
}


CURRENT_DDL = {
    'devices': LEGACY_DDL['devices'].replace(
        'device TEXT PRIMARY KEY', 'id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL UNIQUE'),
    **{name: LEGACY_DDL[name].replace(
        'device TEXT PRIMARY KEY REFERENCES devices(device)',
        'device_id INT PRIMARY KEY NOT NULL REFERENCES devices(id), device TEXT NOT NULL UNIQUE')
       for name in ('host_identities', 'execution_eligibility')},
}


def _ddl_tokens(sql):
    # SQLite quotes identifiers during the reviewed table rename. Normalize
    # simple identifier quotes, not string literals or constraint expressions.
    tokens = re.findall(r"'[^']*(?:''[^']*)*'|\"[A-Za-z_][A-Za-z_0-9_]*\"|[A-Za-z_][A-Za-z_0-9_]*|[^\s]", sql)
    normal = [token if token.startswith("'") else token.strip('"').lower() for token in tokens]
    if normal[:5] == ['create', 'table', 'if', 'not', 'exists']:
        del normal[2:5]
    return normal[:-1] if normal and normal[-1] == ';' else normal


def _verify_ddl(db, tables, definitions):
    for name, expected in definitions.items():
        if not tables[name]:
            continue
        row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        if not row or not row[0] or _ddl_tokens(row[0]) != _ddl_tokens(expected):
            raise RuntimeError('unexpected enrollment schema definition; operator review required')


def _columns(db, table):
    return {row[1]: row[5] for row in db.execute(f'PRAGMA table_xinfo({table})')}


def _schema_state(db):
    tables = {name: _columns(db, name) for name in PROJECTIONS}
    devices, host, eligibility = (tables[name] for name in PROJECTIONS)
    legacy = {name: set(columns.split(',')) for name, columns in PROJECTIONS.items()}
    current = {name: cols | {'id' if name == 'devices' else 'device_id'}
               for name, cols in legacy.items()}
    def matches(expected):
        return all(set(tables[name]) == expected[name] or
                   (name == 'execution_eligibility' and not tables[name])
                   for name in tables)
    if matches(current) and devices.get('id') == 1 and host.get('device_id') == 1 and (not eligibility or eligibility.get('device_id') == 1):
        _verify_ddl(db, tables, CURRENT_DDL)
        for table in ['host_identities'] + (['execution_eligibility'] if eligibility else []):
            if not any(row[2:5] == ('devices', 'device_id', 'id') for row in db.execute(f'PRAGMA foreign_key_list({table})')):
                raise RuntimeError('unexpected enrollment relationship; operator review required')
            if db.execute(f'SELECT 1 FROM {table} AS child LEFT JOIN devices AS parent ON parent.id=child.device_id WHERE parent.id IS NULL OR child.device<>parent.device LIMIT 1').fetchone():
                raise RuntimeError('enrollment relationship mismatch; operator review required')
        return 'current'
    if matches(legacy) and devices.get('device') == 1 and host.get('device') == 1 and (not eligibility or eligibility.get('device') == 1):
        # Reconstruct only the reviewed schema. Do not silently discard local DDL.
        _verify_ddl(db, tables, LEGACY_DDL)
        if db.execute("SELECT 1 FROM sqlite_master WHERE tbl_name IN ('devices','host_identities','execution_eligibility') AND type IN ('index','trigger') AND sql IS NOT NULL LIMIT 1").fetchone():
            raise RuntimeError('unexpected enrollment schema objects; operator review required')
        return 'legacy'
    raise RuntimeError('unexpected enrollment schema; operator review required')


def _check_integrity(db):
    if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
        raise RuntimeError('enrollment integrity check failed')
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise RuntimeError('enrollment foreign-key check failed; operator review required')


PROJECTIONS = {
    'devices': 'device,public_key,address,state,operation_id',
    'host_identities': 'device,operation_id,wireguard_identity,host_public_key,enrollment_binding,state,created_at,valid_until',
    'execution_eligibility': 'device,host_public_key,enabled,updated_at,updated_by',
}


def _projection(db, name):
    return db.execute(f'SELECT {PROJECTIONS[name]} FROM {name} ORDER BY device').fetchall()


def _statements(text):
    buffer = ''
    for line in text.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ''
    if buffer.strip():
        raise RuntimeError('incomplete migration SQL')


def apply_in_transaction(db, sql):
    """Apply 001 inside a caller-held write transaction with foreign keys disabled."""
    if not db.in_transaction or db.execute('PRAGMA foreign_keys').fetchone() != (0,):
        raise RuntimeError('001 requires a caller-held reconstruction transaction')
    if _schema_state(db) != 'legacy':
        raise RuntimeError('enrollment schema changed before migration')
    if db.execute("SELECT 1 FROM provisioning_resets WHERE state='pending' LIMIT 1").fetchone() or db.execute("SELECT 1 FROM operations WHERE state IN ('reserved','config_written','runtime_applied') LIMIT 1").fetchone():
        raise RuntimeError('pending lifecycle operation; defer migration')
    has_eligibility = bool(_columns(db, 'execution_eligibility'))
    names = ['devices', 'host_identities'] + (['execution_eligibility'] if has_eligibility else [])
    before = {name:_projection(db, name) for name in names}
    for statement in _statements(sql):
        db.execute(statement)
    if not has_eligibility:
        db.execute('DROP TABLE execution_eligibility')
    if _schema_state(db) != 'current':
        raise RuntimeError('target enrollment schema mismatch')
    if any(_projection(db, name) != before[name] for name in names):
        raise RuntimeError('enrollment data preservation check failed')
    _check_integrity(db)


def migrate(path: Path, backup_dir: Path):
    """Caller has quiesced existing writers. Return status only, never ledger values."""
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('unsafe or missing enrollment ledger')
    if backup_dir.is_symlink() or not backup_dir.is_dir():
        raise RuntimeError('unsafe or missing backup directory')
    sql = SQL.read_text(encoding='utf-8')
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as db:
        db.execute('PRAGMA foreign_keys=OFF')  # SQLite table reconstruction connection only.
        _check_integrity(db)
        if _schema_state(db) == 'current':
            return 'already_current'
        before_version = db.execute('PRAGMA data_version').fetchone()[0]
        fd, backup = tempfile.mkstemp(prefix='enrollment-pre-001-', suffix='.sqlite3', dir=backup_dir)
        os.close(fd)
        with closing(sqlite3.connect(backup)) as saved:
            db.backup(saved)
            _check_integrity(saved)
            if _schema_state(saved) != 'legacy':
                raise RuntimeError('backup schema mismatch')
        db.execute('BEGIN IMMEDIATE')
        try:
            if db.execute('PRAGMA data_version').fetchone()[0] != before_version:
                raise RuntimeError('enrollment changed during backup; stop and review')
            apply_in_transaction(db, sql)
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise
        finally:
            db.execute('PRAGMA foreign_keys=ON')
    return 'migrated'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--backup-dir', type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    if args.check:
        if args.ledger.is_symlink() or not args.ledger.is_file():
            raise RuntimeError('unsafe or missing enrollment ledger')
        with closing(sqlite3.connect(args.ledger.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            print(_schema_state(db))
    else:
        if args.backup_dir is None:
            parser.error('--backup-dir is required for --apply')
        print(migrate(args.ledger, args.backup_dir))


if __name__ == '__main__':
    main()
