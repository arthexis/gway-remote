"""First, isolated receipt migration prototype (#981).

Data-only snapshot and publication to a NEW private database. No CLI, policy
switch, live database replacement, cross-account privilege, or gate thaw.
The caller must independently establish cgroup drain; this module checks
only ledger evidence. Production migration is deliberately not wired.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
from contextlib import closing

from .node_exec_worker import Jobs, MAX_HISTORY, MAX_TOMBSTONES, MAX_OUTPUT
from .node_exec_contract import validate_request_id, validate_command, DEFAULT_MEMORY_BYTES, validate_profile_memory
from .periodic_health_contract import request_id as periodic_id

TABLES = {
    "jobs": ("id","node","command","status","created_at","started_at","finished_at",
             "exit_code","output","truncated","cancel_requested","launch_diagnostic"),
    "job_tombstones": ("id","node","command_sha256","status"),
    "job_runtime_profile": ("id","seconds","transition_allowed","memory_max_bytes"),
    "health_probe_jobs": ("id",),
    "periodic_health_jobs": ("id","slot"),
    "periodic_health_clock": ("singleton","slot"),
    "periodic_health_priority": ("singleton","slot"),
}
TERMINAL={"succeeded","failed","timed_out","cancelled","unknown"}
MAX_ROWS=2*MAX_TOMBSTONES+4096
MAX_BYTES=64*1024*1024


def _private(path, *, directory=False):
    info=Path(path).lstat()
    kind=stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("private migration path required")
    if not directory and info.st_nlink!=1:
        raise PermissionError("linked migration database refused")


def _encoded(value):
    if type(value) is bytes:
        return ["blob",base64.b64encode(value).decode("ascii")]
    if value is None or type(value) in (int,str):
        return [type(value).__name__,value]
    raise ValueError("unsupported SQLite value")


def digest(rows):
    h=hashlib.sha256()
    for table,columns in TABLES.items():
        h.update(json.dumps([table,columns],separators=(",",":")).encode()+b"\n")
        for row in rows[table]:
            h.update(json.dumps([_encoded(v) for v in row],separators=(",",":"),
                                ensure_ascii=True).encode()+b"\n")
    return h.hexdigest()


def validate(rows,node):
    if set(rows)!=set(TABLES):
        raise ValueError("unexpected history tables")
    total=0
    for table,columns in TABLES.items():
        values=rows[table]
        if len(values)>MAX_ROWS:
            raise ValueError("history row limit")
        keys=[r[0] for r in values]
        if keys!=sorted(set(keys)) or any(len(r)!=len(columns) for r in values):
            raise ValueError("invalid canonical rows")
        for r in values:
            total+=sum(len(v) if type(v) in (bytes,str) else 8 for v in r)
            if total>MAX_BYTES:
                raise ValueError("history byte limit")
            if table not in ("periodic_health_clock","periodic_health_priority"):
                validate_request_id(r[0])
    ids=set()
    for r in rows["jobs"]:
        validate_command(node,r[2])
        if (r[1]!=node or r[3] not in TERMINAL or type(r[8]) is not bytes
                or len(r[8])>MAX_OUTPUT or r[9] not in (0,1) or r[10] not in (0,1)
                or not isinstance(r[4],str) or not isinstance(r[6],str)):
            raise ValueError("nonterminal or invalid receipt")
        ids.add(r[0])
    for r in rows["job_tombstones"]:
        if (r[0] in ids or r[1]!=node or r[3] not in TERMINAL
                or not isinstance(r[2],str) or not re.fullmatch("[0-9a-f]{64}",r[2])):
            raise ValueError("invalid tombstone")
        ids.add(r[0])
    if len(rows["job_tombstones"])>MAX_TOMBSTONES:
        raise ValueError("tombstone capacity exceeded")
    for r in rows["job_runtime_profile"]:
        validate_profile_memory(r[1], r[3])
        if r[0] not in ids or r[1] not in (300,900) or r[2]!=0:
            raise ValueError("invalid profile binding")
    jobs={r[0]:r for r in rows["jobs"]}
    periodic=set()
    for rid,slot in rows["periodic_health_jobs"]:
        if rid not in jobs or type(slot) is not int or slot<0 or periodic_id(node,slot)!=rid:
            raise ValueError("invalid periodic binding")
        periodic.add(rid)
    if len(jobs)-len(periodic)>MAX_HISTORY:
        raise ValueError("receipt capacity exceeded")
    for (rid,) in rows["health_probe_jobs"]:
        if rid not in ids or rid in periodic:
            raise ValueError("invalid probe binding")
    for table in ("periodic_health_clock","periodic_health_priority"):
        for key,slot in rows[table]:
            if key!=1 or type(slot) is not int or slot<0:
                raise ValueError("invalid periodic marker")
    return digest(rows)


def snapshot(path,token,node):
    """Read without modifying the source schema or acquiring a new fence."""
    validate_request_id(token)
    path=Path(path)
    _private(path.parent,directory=True)
    _private(path)
    if path.stat().st_size>2*MAX_BYTES:
        raise ValueError("history database exceeds fixture size limit")
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables!=set(TABLES)|{"job_cleanup","job_admission_gate","gway_exec_schema_stamp"}:
            raise ValueError("unknown history schema")
        if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
            raise ValueError("history integrity failure")
        if db.execute("SELECT token FROM job_admission_gate").fetchall()!=[(token,)]:
            raise PermissionError("migration fence ownership mismatch")
        if db.execute("SELECT 1 FROM job_cleanup LIMIT 1").fetchone():
            raise ValueError("pending cleanup")
        rows={}
        for table,columns in TABLES.items():
            observed = tuple(r[1] for r in db.execute("PRAGMA table_info("+table+")"))
            projection = columns
            if table == "job_runtime_profile" and observed == columns[:-1]:
                projection = columns[:-1] + (str(DEFAULT_MEMORY_BYTES),)
            elif observed != columns:
                raise ValueError("unknown history columns")
            values=db.execute("SELECT "+",".join(projection)+" FROM "+table+
                              " ORDER BY "+columns[0]+" LIMIT ?",(MAX_ROWS+1,)).fetchall()
            rows[table]=values
        return rows,validate(rows,node)


def publish_new(rows,expected,token,node,destination):
    """Publish ONLY an absent path in a private fixture directory.

    An existing exact fenced destination is accepted as recovery evidence;
    conflicts are never overwritten. A crash after atomic link but before
    unlink may leave a private staging link and is deliberately fail closed.
    """
    validate_request_id(token)
    if validate(rows,node)!=expected:
        raise ValueError("snapshot digest mismatch")
    dest=Path(destination)
    _private(dest.parent,directory=True)
    if os.path.lexists(dest):
        if snapshot(dest,token,node)[1]!=expected:
            raise ValueError("destination conflict")
        # A previous publication may have lost its directory-sync ACK.
        with dest.open("rb") as stream:
            os.fsync(stream.fileno())
        fd=os.open(dest.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return "recovered"
    with tempfile.TemporaryDirectory(prefix=".migration-",dir=dest.parent) as tmp:
        staged=Path(tmp)/"jobs.sqlite3"
        jobs=Jobs(staged,max_active=1)
        with jobs.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for table,columns in TABLES.items():
                db.executemany("INSERT INTO "+table+" ("+",".join(columns)+") VALUES ("+
                               ",".join("?" for _ in columns)+")",rows[table])
            db.execute("INSERT INTO job_admission_gate VALUES (1,?)",(token,))
        if snapshot(staged,token,node)[1]!=expected:
            raise ValueError("staged history mismatch")
        # No active connections and no sidecars at the publication boundary.
        if any(staged.with_name(staged.name+suffix).exists() for suffix in ("-wal","-shm","-journal")):
            raise RuntimeError("staged database sidecars remain")
        with staged.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(staged,dest,follow_symlinks=False)  # no overwrite, same filesystem
        staged.unlink()
        fd=os.open(dest.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return "published"
