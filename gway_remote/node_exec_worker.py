"""Local-only M3 B2a job runner. NO network or MCP execution endpoint.

Invoke as dedicated unprivileged gway-exec user, with a working systemd --user
manager. Future Watchtower B2b transport must authenticate separately.
"""
from __future__ import annotations

import codecs
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import pwd
import signal
import sqlite3
from . import PACKAGE_DIRECTORY
from .exec_sqlite_schema import ensure_schema
import stat
import subprocess
import sys
import time

from .node_exec_contract import (DEFAULT_LIMITS, validate_command, validate_request_id,
                                 validate_transition, experimental_runtime_seconds,
                                 DEFAULT_MEMORY_BYTES, MAX_PROFILE_MEMORY_CAPACITY, validate_profile_memory, PROFILE_SLOT_COSTS,
                                 runtime_drain_budget, SYSTEMD_RUNTIME_MARGIN_SECONDS,
                                 STALE_RUNTIME_MARGIN_SECONDS, SYSTEMD_STOP_GRACE_SECONDS,
                                 LAUNCH_ACK_SECONDS, UNIT_PROBE_SECONDS)
from .node_exec_identity import (DEFAULT_USER, command_environment,
                                 executor_path, require_account, selected_user, state_dir)

ACCOUNT = DEFAULT_USER
DEFAULT_STATE = Path("/var/lib/gway-exec/jobs.sqlite3")
MAX_OUTPUT = DEFAULT_LIMITS["max_output_bytes"]
MAX_ACTIVE = DEFAULT_LIMITS["concurrent_jobs_per_node"]
# Fixed cap protects memory on large hosts; configurable per-node below.
MAX_ACTIVE_CEILING = 8
EXECUTOR_CONFIG = Path("/etc/gway-remote/executor.json")
MAX_HISTORY = 256
MAX_TOMBSTONES = 100000
JOB_TIMEOUT = DEFAULT_LIMITS["job_timeout_seconds"]


def _runtime_seconds(row):
    # Legacy/default records keep the existing 60-second policy. The local
    # experimental path persists its explicit budget at reservation time.
    return row["runtime_seconds"] if row["runtime_seconds"] is not None else JOB_TIMEOUT


def _is_stale(row):
    try:
        created = datetime.fromisoformat(row["created_at"])
        return created.tzinfo is not None and created <= (
            datetime.now(timezone.utc) - timedelta(
                seconds=_runtime_seconds(row) + STALE_RUNTIME_MARGIN_SECONDS))
    except (TypeError, ValueError):
        return False


def _permit_profile_transition(db, job_id, allowed):
    # Only within the same write transaction as the queued state change.
    db.execute("UPDATE job_runtime_profile SET transition_allowed=? WHERE id=?",
               (int(allowed), job_id))


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def user_manager_env():
    """Build a trusted user-bus environment, never from SSH/sudo input."""
    require_account()
    uid = os.geteuid()
    account = pwd.getpwuid(uid)
    runtime = Path("/run/user") / str(uid)
    try:
        info = runtime.lstat()
        bus = (runtime / "bus").lstat()
    except FileNotFoundError:
        raise RuntimeError("executor user manager unavailable") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or info.st_mode & 0o022
            or not stat.S_ISSOCK(bus.st_mode) or bus.st_uid != uid):
        raise RuntimeError("executor user manager unavailable")
    return {
        "PATH": executor_path(account.pw_name),
        "HOME": account.pw_dir,
        "USER": account.pw_name,
        "LOGNAME": account.pw_name,
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + str(runtime / "bus"),
    }


def launch_failure(exc):
    """Return fixed, non-sensitive error categories, never subprocess stderr."""
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    if isinstance(stderr, str) and (
            "Failed to connect to bus" in stderr or "No medium found" in stderr):
        return "systemd user bus unavailable"
    if isinstance(stderr, str) and "Failed to start transient service unit" in stderr:
        return "systemd transient unit rejected"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "systemd launch timeout"
    if isinstance(exc, FileNotFoundError):
        return "systemd launcher missing"
    return "systemd launch failed"


def configured_max_active(path=EXECUTOR_CONFIG):
    """Use up to eight weighted slots within the bounded physical memory budget."""
    detected = min(MAX_ACTIVE_CEILING, max(1, profile_memory_capacity() // DEFAULT_MEMORY_BYTES))
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return detected
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022):
        raise PermissionError("unsafe executor configuration")
    with path.open(encoding="utf-8") as stream:
        config = json.load(stream)
    if type(config) is not dict or set(config) != {"max_active"}:
        raise ValueError("invalid executor configuration")
    value = config["max_active"]
    if value == "auto":
        return detected
    if type(value) is not int or not 1 <= value <= MAX_ACTIVE_CEILING:
        raise ValueError("invalid executor concurrency")
    return value


def profile_memory_capacity():
    """Reserve at most half physical RAM, capped at 2 GiB, without using swap as capacity."""
    try:
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemTotal:"):
                    fields = line.split()
                    if len(fields) == 3 and fields[2] == "kB":
                        return min(int(fields[1]) * 1024 // 2, MAX_PROFILE_MEMORY_CAPACITY)
    except (OSError, ValueError):
        pass
    return 0


def unit_name(job_id):
    if len(job_id) != 32 or not all(c in "0123456789abcdef" for c in job_id):
        raise ValueError("invalid job ID")
    return "gway-exec-" + job_id + ".service"


CGROUP_ROOT = Path("/sys/fs/cgroup")


def _cgroup_identity():
    # Use the kernel's own cgroup-v2 view; no caller-supplied paths.
    (CGROUP_ROOT / "cgroup.controllers").read_text()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    # Require the same cgroup AND mount namespace: a different view could
    # falsely report an existing cgroup as absent.
    namespace = ":".join(str(Path("/proc/self/ns/" + kind).stat().st_ino)
                         for kind in ("cgroup", "mnt"))
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        if fields[4] == str(CGROUP_ROOT):
            mounts.append((fields[3], right.split()[0]))
    if mounts != [("/", "cgroup2")]:
        raise RuntimeError("unverified cgroup mount")
    return boot, namespace


def memory_delegated(uid=None):
    """Read only the unified hierarchy for the selected systemd user manager."""
    uid = os.geteuid() if uid is None else uid
    manager = CGROUP_ROOT / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service"
    try:
        _cgroup_identity()
        control = (manager / "cgroup.subtree_control").stat()
        return (control.st_uid == uid and bool(control.st_mode & stat.S_IWUSR)
                and all("memory" in (path / "cgroup.controllers").read_text().split()
                        for path in (CGROUP_ROOT, manager)))
    except (OSError, ValueError, RuntimeError):
        return False


def _memory_matches(group, job_id, expected):
    try:
        limit = _cgroup_path(group, job_id) / "memory.max"
        return limit.read_text().strip() == str(expected)
    except (OSError, ValueError):
        return False


def _cgroup_path(group, job_id):
    parts = group.split("/")
    if (not group.startswith("/") or len(parts) < 2
            or any(part in ("", ".", "..") for part in parts[1:])
            or parts[-1] != unit_name(job_id)):
        raise ValueError("unbound job cgroup")
    return CGROUP_ROOT.joinpath(*parts[1:])


def _capture_cgroup(job_id):
    boot, namespace = _cgroup_identity()
    groups = [line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
              if line.startswith("0::")]
    if len(groups) != 1:
        raise RuntimeError("job cgroup unavailable")
    path = _cgroup_path(groups[0], job_id)
    # The worker itself must be a member before it starts any user command.
    if str(os.getpid()) not in (path / "cgroup.procs").read_text().split():
        raise RuntimeError("job cgroup membership unavailable")
    return groups[0], boot, namespace


def _boot_changed(record):
    """A verified, different kernel boot permits early unknown recovery."""
    if not record["boot"]:
        return False
    try:
        boot, _ = _cgroup_identity()
        return bool(boot and boot != record["boot"])
    except (OSError, ValueError, RuntimeError):
        return False


def _cleanup_evidence(job_id, record):
    """True only for an empty/removed bound cgroup, or a different kernel boot."""
    try:
        path = _cgroup_path(record["cgroup"], job_id)
        boot, namespace = _cgroup_identity()
        if boot != record["boot"]:
            return True  # No task from the previous kernel boot survives.
        if namespace != record["namespace"]:
            return False
        try:
            path.stat()
        except FileNotFoundError:
            # A cgroup with live tasks cannot be removed by the kernel.
            return True
        values = [line.split() for line in (path / "cgroup.events").read_text().splitlines()]
        populated = [value for key, value in values if key == "populated"]
        return populated == ["0"]
    except (OSError, ValueError, RuntimeError):
        return False


def _migrate_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, node TEXT NOT NULL, command TEXT NOT NULL,
        status TEXT NOT NULL, created_at TEXT NOT NULL,
        started_at TEXT, finished_at TEXT, exit_code INTEGER,
        output BLOB NOT NULL DEFAULT X'', truncated INTEGER NOT NULL DEFAULT 0,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        launch_diagnostic TEXT NOT NULL DEFAULT \'\'
    )""")
    if "launch_diagnostic" not in {row[1] for row in db.execute("PRAGMA table_info(jobs)")}: 
        db.execute("ALTER TABLE jobs ADD COLUMN launch_diagnostic TEXT NOT NULL DEFAULT \'\'")
    db.execute("""CREATE TABLE IF NOT EXISTS job_tombstones (
        id TEXT PRIMARY KEY, node TEXT NOT NULL, command_sha256 TEXT NOT NULL,
        status TEXT NOT NULL
    )""")
    # Separate table makes the migration idempotent and preserves the
    # schema-1 public result. A staged outcome still consumes capacity.
    db.execute("""CREATE TABLE IF NOT EXISTS job_cleanup (
        id TEXT PRIMARY KEY, cgroup TEXT NOT NULL, boot TEXT NOT NULL,
        namespace TEXT NOT NULL, outcome TEXT,
        exit_code INTEGER, output BLOB NOT NULL DEFAULT X'',
        truncated INTEGER NOT NULL DEFAULT 0
    )""")
    # SQLite triggers protect against already-imported older workers
    # and dispatchers too. Keep the gate even when rolling back code.
    # Experimental rows survive terminal receipt compaction so a
    # request ID can never be rebound to another execution budget.
    db.execute("""CREATE TABLE IF NOT EXISTS job_runtime_profile (
        id TEXT PRIMARY KEY, seconds INTEGER NOT NULL CHECK(seconds IN (300,900)),
        transition_allowed INTEGER NOT NULL DEFAULT 0 CHECK(transition_allowed IN (0,1))
    )""")
    if "memory_max_bytes" not in {row[1] for row in db.execute("PRAGMA table_info(job_runtime_profile)")}:
        db.execute("ALTER TABLE job_runtime_profile ADD COLUMN memory_max_bytes INTEGER NOT NULL DEFAULT 134217728 CHECK(memory_max_bytes=134217728 OR (seconds=300 AND memory_max_bytes=536870912) OR (seconds=900 AND memory_max_bytes=1073741824))")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_runtime_memory_immutable
        BEFORE UPDATE OF memory_max_bytes ON job_runtime_profile
        BEGIN SELECT RAISE(ABORT, 'runtime memory immutable'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_runtime_profile_immutable
        BEFORE UPDATE OF seconds ON job_runtime_profile
        BEGIN SELECT RAISE(ABORT, 'runtime profile immutable'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_runtime_profile_guard
        BEFORE UPDATE OF status ON jobs
        WHEN OLD.status='queued' AND NEW.status<>OLD.status
        AND EXISTS (SELECT 1 FROM job_runtime_profile
                    WHERE id=OLD.id AND transition_allowed=0)
        BEGIN SELECT RAISE(ABORT, 'profile-aware executor required'); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS job_admission_gate (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        token TEXT NOT NULL
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_admission_closed
        BEFORE INSERT ON jobs WHEN EXISTS (SELECT 1 FROM job_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'executor admission closed'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_cleanup_protect_update
        BEFORE UPDATE OF status ON jobs
        WHEN NEW.status NOT IN ('queued','running')
        AND EXISTS (SELECT 1 FROM job_cleanup WHERE id=OLD.id)
        BEGIN SELECT RAISE(ABORT, 'cleanup evidence required'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS job_cleanup_protect_delete
        BEFORE DELETE ON jobs
        WHEN EXISTS (SELECT 1 FROM job_cleanup WHERE id=OLD.id)
        BEGIN SELECT RAISE(ABORT, 'cleanup evidence required'); END""")
    db.execute("CREATE TABLE IF NOT EXISTS health_probe_jobs (id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS periodic_health_jobs (id TEXT PRIMARY KEY, slot INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS periodic_health_clock (singleton INTEGER PRIMARY KEY CHECK(singleton=1), slot INTEGER NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS periodic_health_priority (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), slot INTEGER NOT NULL
    )""")


class ExecutorBusy(RuntimeError):
    """Admission reached a capacity guard before claiming a new job."""


CAPACITY_NAME = "gway-remote-capacity.json"
CAPACITY_SCHEMA = "gway-remote/execution-capacity/v1"


def capacity_snapshot(db, capacity):
    """One read snapshot of the same reservations charged by active_slots."""
    import socket
    from .node_exec_contract import EXPERIMENTAL_RUNTIME_PROFILES

    observed = utcnow()
    profiles = {seconds: name for name, seconds in EXPERIMENTAL_RUNTIME_PROFILES.items()}
    profiles[None] = "default"  # No extended binding is the ordinary worker.
    counts = dict.fromkeys(PROFILE_SLOT_COSTS, 0)
    used = cleanup = unknown = reserved = 0
    rows = db.execute("""
        SELECT j.status, j.created_at, r.seconds AS runtime_seconds, c.outcome
        FROM jobs j LEFT JOIN job_runtime_profile r ON r.id=j.id
        LEFT JOIN job_cleanup c ON c.id=j.id
        WHERE j.status IN ('queued','running')""")
    for row in rows:
        profile = profiles[row["runtime_seconds"]]
        cost = PROFILE_SLOT_COSTS[profile]
        used += cost
        if row["outcome"] is not None:
            cleanup += cost
        elif _is_stale(row):
            unknown += cost
        else:
            counts[profile] += 1
            reserved += int(row["status"] == "queued")
    return {"schema": CAPACITY_SCHEMA, "node": socket.gethostname().split(".")[0],
            "observed_at": observed, "ttl_seconds": 60, "capacity": capacity,
            "used": used, "profiles": counts, "reserved": reserved,
            "cleanup_slots": cleanup, "unknown_slots": unknown}


def publish_capacity(jobs, db=None):
    """Reuse the private tmpfs publisher without refreshing deployment evidence."""
    try:
        from .local_status_snapshot import runtime_directory, _write_projection
        if jobs.path != state_dir(selected_user()) / "jobs.sqlite3":
            return False
        path = runtime_directory() / CAPACITY_NAME
        if db is None:
            # Periodic observation must not create, migrate or reconcile anything.
            from contextlib import closing
            info = jobs.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return False
            with closing(sqlite3.connect(jobs.path.as_uri() + "?mode=ro", uri=True, timeout=0)) as reader:
                reader.row_factory = sqlite3.Row
                # Use the same read transaction for the maintenance fence and
                # reservations. Busy, absent or incompatible ledgers cannot renew.
                reader.execute("BEGIN")
                if reader.execute("SELECT 1 FROM job_admission_gate LIMIT 1").fetchone():
                    return False
                if not reader.execute("SELECT 1 FROM gway_exec_schema_stamp "
                                      "WHERE namespace='node_jobs' AND revision=3").fetchone():
                    return False
                snapshot = capacity_snapshot(reader, jobs.max_active)
        else:
            snapshot = capacity_snapshot(db, jobs.max_active)
        return _write_projection(path, snapshot)
    except Exception:
        # Display failures must never turn a committed reservation into a failed launch.
        return False


def refresh_local_capacity():
    """In-process hook for the existing, priority-gated system-info timer."""
    try:
        jobs = Jobs()
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return publish_capacity(jobs)


class Jobs:
    def __init__(self, path=None, *, max_active=None):
        self.path = Path(path if path is not None else state_dir(selected_user()) / "jobs.sqlite3")
        if max_active is None:
            max_active = configured_max_active()
        if type(max_active) is not int or not 1 <= max_active <= MAX_ACTIVE_CEILING:
            raise ValueError("invalid executor concurrency")
        self.max_active = max_active
        self._validate_dir()

    def _validate_dir(self):
        parent = self.path.parent
        mode = parent.lstat()
        if not stat.S_ISDIR(mode.st_mode) or mode.st_mode & 0o077 or mode.st_uid != os.geteuid():
            raise PermissionError("job storage directory must be owned by executor and mode 0700")
        if self.path.is_symlink():
            raise PermissionError("job database must not be symlink")

    @contextmanager
    def connection(self, *, observe=False):
        self._validate_dir()
        if self.path.exists():
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("unsafe job database")
        old = os.umask(0o077)
        try:
            db = sqlite3.connect(self.path, timeout=5)
        finally:
            os.umask(old)
        db.row_factory = sqlite3.Row
        try:
            ensure_schema(db, "node_jobs", 3, _migrate_schema)
            with db:
                yield db
            if observe:
                # Only committed state, outside the admission write lock.
                publish_capacity(self, db)
        finally:
            db.close()

    @staticmethod
    def active_slots(db):
        return db.execute(
            "SELECT coalesce(sum(CASE r.seconds WHEN 300 THEN 2 WHEN 900 THEN 3 ELSE 1 END),0) "
            "FROM jobs j LEFT JOIN job_runtime_profile r ON r.id=j.id "
            "WHERE j.status IN ('queued','running')").fetchone()[0]

    def reconcile_stale_capacity(self, needed_slots=1):
        """Recover lost systemd units only when the bounded job pool is full.

        A just-queued worker may not have launched its systemd unit yet.
        Never probe those jobs, never re-submit a command, and never touch
        rows when the bus/worker state cannot be confirmed.
        """
        with self.connection() as db:
            active = self.active_slots(db)
            if active + needed_slots <= self.max_active:
                return 0
            # Limit systemd probes: each may cost up to five seconds and the
            # relay has a fifteen-second SSH deadline.
            candidates = db.execute(
                "SELECT j.id,j.status,j.created_at,c.outcome,c.boot,r.seconds AS runtime_seconds "
                "FROM jobs j LEFT JOIN job_cleanup c ON c.id=j.id "
                "LEFT JOIN job_runtime_profile r ON r.id=j.id "
                "WHERE j.status IN ('queued','running') "
                "ORDER BY (c.outcome IS NOT NULL) DESC,j.created_at,j.id LIMIT ?",
                (MAX_ACTIVE_CEILING,)
            ).fetchall()
        changed = 0
        attempted = 0
        for row in candidates:
            if (row["outcome"] is None and not _is_stale(row)
                    and not (row["status"] == "running" and _boot_changed(row))):
                continue
            if attempted == 2:
                break
            original = self.row(row["id"])["status"]
            if original not in ("queued", "running"):
                continue
            attempted += 1
            final = self.reconcile(row["id"])
            if final not in ("queued", "running"):
                changed += 1
        return changed

    @staticmethod
    def _periodic_priority(db, now):
        """Reserve just one slot near the next scheduled probe after a busy tick."""
        from .periodic_health_contract import INTERVAL
        row = db.execute("SELECT slot FROM periodic_health_priority WHERE singleton=1").fetchone()
        if row is None:
            return False
        slot = row["slot"]
        # Drain a normal 60s job plus launch/cleanup margin before the tick.
        # Never extend the window on retries or reserve capacity permanently.
        if not slot*INTERVAL-95 <= now < slot*INTERVAL+60:
            return False
        return not db.execute("SELECT 1 FROM periodic_health_jobs WHERE slot=?", (slot,)).fetchone()

    @staticmethod
    def _defer_periodic(db, slot, now_slot):
        # A confirmed busy tick is not a queued command. Do not retry that
        # request ID; give the next timer tick a bounded opportunity instead.
        if slot == now_slot:
            db.execute("INSERT INTO periodic_health_priority VALUES (1,?) "
                       "ON CONFLICT(singleton) DO UPDATE SET slot=max(slot,excluded.slot)",
                       (slot+1,))
            db.commit()
        raise ExecutorBusy("executor busy")

    def submit(self, node, command, *, request_id=None, execute=subprocess.run, python=sys.executable, health_probe=False, periodic_slot=None, experimental_profile=None, memory_max_bytes=None):
        validate_command(node, command)
        # Only negotiated profiles carry enlarged memory budgets.
        # Health and periodic probes retain the ordinary limits.
        budget = (experimental_runtime_seconds(experimental_profile)
                  if experimental_profile is not None else JOB_TIMEOUT)
        memory = DEFAULT_MEMORY_BYTES if memory_max_bytes is None else memory_max_bytes
        if experimental_profile is not None:
            validate_profile_memory(budget, memory)
        elif memory_max_bytes is not None:
            raise ValueError("memory budget requires a negotiated profile")
        if experimental_profile is not None and (health_probe or periodic_slot is not None):
            raise PermissionError("experimental runtime denied for health probes")
        # Avoid fallback to root, system manager or a shell on the submitting host.
        require_account()
        # The upstream relay owns a stable request ID across retries. Reusing
        # it with different command bytes/node is an error, never another job.
        if request_id is None:
            import secrets
            job_id = secrets.token_hex(16)
        else:
            job_id = validate_request_id(request_id)
        if type(health_probe) is not bool:
            raise ValueError('invalid job purpose')
        if health_probe:
            from .mcp_health_probe_contract import NODE, nonce_command
            if node!=NODE or command!=nonce_command(job_id):raise PermissionError('probe command denied')
        from .periodic_health_contract import COMMAND, slot_for, validate_probe, NODE_RETENTION, current_slot
        is_periodic = periodic_slot is not None
        if is_periodic:
            if health_probe or command != COMMAND or periodic_slot != validate_probe(node, job_id, submit=True):
                raise PermissionError('periodic probe binding denied')
        elif slot_for(node, job_id) is not None:
            raise PermissionError('request ID reserved for periodic probe')
        # Old queued/running rows without an actual systemd unit must not
        # consume capacity forever. Reconcile aged or recoverable managed rows
        # before the admission transaction, so we never nest SQLite write locks.
        slots = PROFILE_SLOT_COSTS[experimental_profile or "default"]
        if not is_periodic:
            self.reconcile_stale_capacity(slots)
        else:
            # Only reconcile our own aged worker after confirming its actual
            # unit state. Never cancel or reconcile ordinary jobs for a probe.
            cutoff = (datetime.now(timezone.utc) - timedelta(seconds=JOB_TIMEOUT+30)).isoformat()
            with self.connection() as db:
                stale = db.execute("SELECT j.id FROM jobs j JOIN periodic_health_jobs p ON j.id=p.id WHERE j.status IN ('queued','running') AND j.created_at < ? ORDER BY j.created_at LIMIT 1",(cutoff,)).fetchone()
            if stale:
                self.reconcile(stale['id'])
        with self.connection(observe=True) as db:
            db.execute("BEGIN IMMEDIATE")
            # Retire only expired terminal periodic records, never ordinary jobs.
            if is_periodic:
                high = db.execute("SELECT slot FROM periodic_health_clock WHERE singleton=1").fetchone()
                now_slot = current_slot()
                if high and (now_slot < high["slot"] or periodic_slot < high["slot"]-1):
                    raise PermissionError("periodic probe clock regression")
                db.execute("INSERT OR REPLACE INTO periodic_health_clock VALUES (1,?)",(now_slot,))
                cutoff = now_slot - NODE_RETENTION
                db.execute("DELETE FROM jobs WHERE id IN (SELECT id FROM periodic_health_jobs WHERE slot < ?) AND status NOT IN ('queued','running')", (cutoff,))
                db.execute("DELETE FROM periodic_health_jobs WHERE slot < ? AND id NOT IN (SELECT id FROM jobs)", (cutoff,))
            periodic = db.execute('SELECT slot FROM periodic_health_jobs WHERE id=?',(job_id,)).fetchone()
            if periodic is not None and (not is_periodic or periodic['slot'] != periodic_slot):
                raise PermissionError('periodic probe identity conflict')
            marked=bool(db.execute('SELECT 1 FROM health_probe_jobs WHERE id=?',(job_id,)).fetchone())
            profile = db.execute("SELECT seconds,memory_max_bytes FROM job_runtime_profile WHERE id=?", (job_id,)).fetchone()
            stored_budget = profile["seconds"] if profile is not None else None
            wanted_budget = budget if experimental_profile is not None else None
            existing = db.execute("SELECT node, command FROM jobs WHERE id=?", (job_id,)).fetchone()
            if existing is not None:
                if stored_budget != wanted_budget or (profile is not None and profile["memory_max_bytes"] != memory):
                    raise ValueError("request ID runtime profile conflict")
                if existing["node"] != node or existing["command"] != command or marked != health_probe or bool(periodic) != is_periodic:
                    raise ValueError("request ID conflict")
                return job_id
            tombstone = db.execute("SELECT node, command_sha256 FROM job_tombstones WHERE id=?", (job_id,)).fetchone()
            if tombstone is not None:
                import hashlib
                digest = hashlib.sha256(command.encode("utf-8")).hexdigest()
                if stored_budget != wanted_budget or (profile is not None and profile["memory_max_bytes"] != memory):
                    raise ValueError("request ID runtime profile conflict")
                if tombstone["node"] != node or tombstone["command_sha256"] != digest or marked != health_probe or is_periodic:
                    raise ValueError("request ID conflict")
                return job_id
            if db.execute("SELECT 1 FROM job_admission_gate").fetchone():
                raise RuntimeError("executor admission closed")
            if memory > DEFAULT_MEMORY_BYTES and not memory_delegated():
                raise RuntimeError("executor admission closed")
            active = self.active_slots(db)
            from .node_exec_contract import RELAY_ONLY_NODE
            managed = node != RELAY_ONLY_NODE
            if active + slots > self.max_active:
                if experimental_profile is not None:
                    raise RuntimeError("experimental runtime capacity exhausted")
                if is_periodic and managed:
                    self._defer_periodic(db, periodic_slot, now_slot)
                raise ExecutorBusy("executor busy")
            if is_periodic and active:
                # Managed nodes may run the fixed hostname probe beside
                # ordinary jobs, without exceeding the existing capacity.
                # Preserve the relay-only ABB isolation contract.
                if not managed:
                    raise ExecutorBusy("executor busy")
                if db.execute("SELECT 1 FROM jobs j JOIN periodic_health_jobs p ON j.id=p.id "
                              "WHERE j.status IN ('queued','running') LIMIT 1").fetchone():
                    self._defer_periodic(db, periodic_slot, now_slot)
            if not is_periodic and managed and active + slots == self.max_active and self._periodic_priority(db,time.time()):
                raise ExecutorBusy("executor busy")
            # Charge queued, running and staged-but-not-cleaned jobs atomically.
            reserved, enlarged = db.execute(
                "SELECT coalesce(sum(coalesce(r.memory_max_bytes,?)),0),"
                "coalesce(max(r.memory_max_bytes),0) FROM jobs j LEFT JOIN job_runtime_profile r ON r.id=j.id "
                "WHERE j.status IN ('queued','running')", (DEFAULT_MEMORY_BYTES,)).fetchone()
            if memory > DEFAULT_MEMORY_BYTES or enlarged > DEFAULT_MEMORY_BYTES:
                reserve = DEFAULT_MEMORY_BYTES if experimental_profile is not None and active + slots < self.max_active else 0
                if reserved + memory + reserve > profile_memory_capacity():
                    if is_periodic and managed:
                        self._defer_periodic(db, periodic_slot, now_slot)
                    raise ExecutorBusy("executor busy")
            count = db.execute("SELECT count(*) FROM jobs WHERE id NOT IN (SELECT id FROM periodic_health_jobs)").fetchone()[0]
            if not is_periodic and count >= MAX_HISTORY:
                oldest = db.execute("SELECT id,node,command,status FROM jobs WHERE status IN "
                                    "('succeeded','failed','cancelled','timed_out','unknown') "
                                    "AND id NOT IN (SELECT id FROM periodic_health_jobs) ORDER BY created_at,id LIMIT 1").fetchone()
                if oldest is None or db.execute("SELECT count(*) FROM job_tombstones").fetchone()[0] >= MAX_TOMBSTONES:
                    raise RuntimeError("job history capacity exceeded")
                import hashlib
                db.execute("INSERT INTO job_tombstones VALUES (?,?,?,?)", (oldest["id"], oldest["node"],
                    hashlib.sha256(oldest["command"].encode("utf-8")).hexdigest(), oldest["status"]))
                db.execute("DELETE FROM jobs WHERE id=?", (oldest["id"],))
            # The capacity and admission checks above are still protected
            # by this same BEGIN IMMEDIATE. History compaction only deletes
            # terminal jobs; it cannot add active work or change the gate.
            if marked:raise PermissionError('orphan probe purpose')
            if is_periodic:
                if periodic is not None or db.execute('SELECT count(*) FROM periodic_health_jobs').fetchone()[0] >= 2 * NODE_RETENTION + 4:
                    raise RuntimeError('periodic health ledger unavailable')
                db.execute('INSERT INTO periodic_health_jobs VALUES (?,?)',(job_id,periodic_slot))
            if health_probe:db.execute('INSERT INTO health_probe_jobs VALUES (?)',(job_id,))
            db.execute("INSERT INTO jobs (id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                       (job_id, node, command, "queued", utcnow()))
            if experimental_profile is not None:
                db.execute("INSERT INTO job_runtime_profile (id,seconds,memory_max_bytes) VALUES (?,?,?)", (job_id, budget, memory))
        # Pin the immutable release selected by this process, not the mutable
        # installation pointer or the job's working directory.
        bootstrap = ("import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
                     "runpy.run_module('gway_remote.node_exec_worker',run_name='__main__')")
        argv = ["systemd-run", "--user", "--collect",
                "--working-directory=" + ("/var/lib/gway-exec" if selected_user() == DEFAULT_USER else str(self.path.parent)),
                "--unit=" + unit_name(job_id),
                "--property=MemoryMax=" + str(memory),
                "--property=TasksMax=" + str(DEFAULT_LIMITS["tasks_max"]),
                "--property=RuntimeMaxSec=" + str(budget + SYSTEMD_RUNTIME_MARGIN_SECONDS),
                "--property=KillMode=control-group",
                "--property=TimeoutStopSec=" + str(SYSTEMD_STOP_GRACE_SECONDS) + "s",
                "--property=Restart=no",
                python, "-I", "-B", "-c", bootstrap, str(PACKAGE_DIRECTORY.parent),
                "--database", str(self.path),
                "--run", job_id]
        try:
            env = user_manager_env()
            execute(argv, capture_output=True, text=True, check=True, timeout=LAUNCH_ACK_SECONDS, env=env)
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            diagnostic = launch_failure(exc)
            if isinstance(exc, RuntimeError):
                diagnostic = "executor user manager unavailable"
            with self.connection(observe=True) as db:
                if isinstance(exc, subprocess.TimeoutExpired):
                    # systemd may have accepted the unit before the ACK was lost.
                    # Preserve the queued claim so a late worker can start once.
                    db.execute("UPDATE jobs SET launch_diagnostic=? WHERE id=? AND status='queued'",
                               (diagnostic, job_id))
                else:
                    db.execute("BEGIN IMMEDIATE")
                    _permit_profile_transition(db, job_id, True)
                    db.execute("UPDATE jobs SET status='failed', finished_at=?, launch_diagnostic=? WHERE id=? AND status='queued'",
                               (utcnow(), diagnostic, job_id))
                    _permit_profile_transition(db, job_id, False)
            raise RuntimeError(diagnostic) from None
        return job_id

    def probe_result(self, job_id):
        import hashlib
        from .mcp_health_probe_contract import NODE, nonce_command, project_result
        command=nonce_command(job_id)
        with self.connection() as db:
            if not db.execute('SELECT 1 FROM health_probe_jobs WHERE id=?',(job_id,)).fetchone():
                if (db.execute('SELECT 1 FROM jobs WHERE id=?',(job_id,)).fetchone()
                        or db.execute('SELECT 1 FROM job_tombstones WHERE id=?',(job_id,)).fetchone()):
                    raise PermissionError('probe receipt denied')
                # Absence is not proof of non-execution and never permits replay.
                return {'schema':1,'node':NODE,'request_id':job_id,
                        'status':'missing','nonce_match':False}
            row=db.execute('SELECT node,command FROM jobs WHERE id=?',(job_id,)).fetchone()
            if row is not None:
                if row['node']!=NODE or row['command']!=command:raise PermissionError('probe binding denied')
            else:
                old=db.execute('SELECT node,command_sha256 FROM job_tombstones WHERE id=?',(job_id,)).fetchone()
                if not old or old['node']!=NODE or old['command_sha256']!=hashlib.sha256(command.encode()).hexdigest():raise PermissionError('probe binding denied')
        return project_result(self.result(job_id,0),job_id)

    def periodic_result(self, node, job_id):
        from .periodic_health_contract import COMMAND, validate_probe
        slot = validate_probe(node, job_id, submit=False)
        with self.connection() as db:
            row = db.execute('SELECT j.node,j.command,p.slot FROM jobs j JOIN periodic_health_jobs p ON j.id=p.id WHERE j.id=?',(job_id,)).fetchone()
            if not row or (row['node'],row['command'],row['slot']) != (node,COMMAND,slot):
                raise PermissionError('periodic probe receipt denied')
        result = self.result(job_id,0)
        status = result['status']
        if status == 'succeeded' and not (result['exit_code']==0 and result['stdout']==node+'\n' and not result['stderr'] and not result['truncated'] and result['cursor'] is None):
            status = 'failed'
        return {'node':node,'request_id':job_id,'status':status}

    def row(self, job_id):
        unit_name(job_id)
        with self.connection() as db:
            record = db.execute("SELECT j.*,r.seconds AS runtime_seconds,r.memory_max_bytes AS bound_bytes FROM jobs j "
                                "LEFT JOIN job_runtime_profile r ON r.id=j.id WHERE j.id=?", (job_id,)).fetchone()
        if record is None:
            raise ValueError("job not found")
        return dict(record)

    def cancellation_requested(self, job_id):
        # Do not load the growing output blob on each pipe read.
        with self.connection() as db:
            row = db.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("job not found")
            return bool(row[0])

    def checkpoint_output(self, job_id, output, truncated):
        """Publish only a running prefix. Never wait for a writer or finalize a job."""
        if len(output) > MAX_OUTPUT:
            raise ValueError("invalid output size")
        try:
            with self.connection() as db:
                db.execute("PRAGMA busy_timeout=0")
                db.execute("UPDATE jobs SET output=?, truncated=? WHERE id=? AND status='running' "
                           "AND length(output)<=? AND NOT EXISTS "
                           "(SELECT 1 FROM job_cleanup WHERE id=? AND outcome IS NOT NULL)",
                           (bytes(output), int(truncated), job_id, len(output), job_id))
        except sqlite3.OperationalError:
            # A missed intermediate snapshot must not interrupt the worker.
            # The authoritative outcome still goes through _save_outcome.
            return False
        return True

    def cleanup_record(self, job_id):
        with self.connection() as db:
            item = db.execute("SELECT * FROM job_cleanup WHERE id=?", (job_id,)).fetchone()
        return dict(item) if item is not None else None

    def finalize_cleanup(self, job_id, *, allow_unknown=False):
        """Publish a staged outcome only after independent kernel cleanup evidence."""
        record = self.cleanup_record(job_id)
        if record is None:
            return False
        if record["outcome"] is None and not allow_unknown:
            # A reboot can prove loss before the reserved runtime expires.
            # Still require independently verified cleanup of this binding.
            allow_unknown = _boot_changed(record)
            if not allow_unknown:
                return False
        if not _cleanup_evidence(job_id, record):
            return False
        with self.connection(observe=True) as db:
            db.execute("BEGIN IMMEDIATE")
            # Re-read under the write lock: a concurrent stage may have won.
            current = db.execute("SELECT * FROM job_cleanup WHERE id=?", (job_id,)).fetchone()
            if current is None or any(current[k] != record[k] for k in ("cgroup", "boot", "namespace")):
                return False
            outcome = current["outcome"]
            if outcome is None and not allow_unknown:
                return False
            state = outcome or "unknown"
            validate_transition("running", state)
            job = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or job["status"] != "running":
                return False
            # The trigger rejects legacy terminal writes while evidence is
            # pending. Delete and publish inside the SAME transaction; a crash
            # rolls both back, and other connections never see the gap.
            db.execute("DELETE FROM job_cleanup WHERE id=?", (job_id,))
            changed = db.execute(
                "UPDATE jobs SET status=?, finished_at=?, exit_code=?, output=?, truncated=? "
                "WHERE id=? AND status='running'",
                (state, utcnow(), current["exit_code"], current["output"],
                 current["truncated"], job_id)).rowcount
            if changed != 1:
                raise RuntimeError("cleanup publication lost its claim")
            return True

    def cleanup_recovery(self, job_id):
        """Local operator diagnostic; bounded and never releases an unverified slot."""
        row = self.row(job_id)
        record = self.cleanup_record(job_id)
        if record is None:
            return {"status": row["status"], "cleanup": "not_tracked"}
        if row["status"] != "running":
            return {"status": row["status"], "cleanup": "ledger_inconsistent"}
        self.reconcile(job_id)
        row = self.row(job_id)
        record = self.cleanup_record(job_id)
        if record is None:
            return {"status": row["status"], "cleanup": "confirmed"}
        return {"status": row["status"], "cleanup": "pending_evidence_or_outcome",
                "outcome_staged": record["outcome"] is not None,
                "capacity_retained": True}

    @staticmethod
    def _maintenance_ledger_idle(db):
        # A terminal unknown preserves uncertainty about the command's
        # outcome; it is not an active reservation. Older compacted entries
        # can lack cgroup cleanup evidence. Require independent live drain
        # evidence for those histories rather than rewriting their outcome.
        terminal = "('succeeded','failed','cancelled','timed_out','unknown')"
        if (db.execute(f"SELECT 1 FROM jobs WHERE status NOT IN {terminal} LIMIT 1").fetchone()
                or db.execute("SELECT 1 FROM job_cleanup LIMIT 1").fetchone()
                or db.execute(f"SELECT 1 FROM job_tombstones WHERE status NOT IN {terminal} LIMIT 1").fetchone()):
            return False
        if (db.execute("SELECT 1 FROM jobs WHERE status='unknown' LIMIT 1").fetchone()
                or db.execute("SELECT 1 FROM job_tombstones WHERE status='unknown' LIMIT 1").fetchone()):
            # Called within the claim transaction or the exactly owned
            # gate's read transaction. If observability is unavailable,
            # preserve the refusal. No gate can prove global quiescence.
            from . import node_exec_update_gate as gate
            try:
                return (gate.units_drained() is True
                        and gate.legacy_dispatchers_drained() is True)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return False
        return True

    def maintenance_gate_idle(self, token):
        """Recheck the exact owned gate and known ledger idleness together."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT token FROM job_admission_gate").fetchone()
            return row is not None and row["token"] == token and self._maintenance_ledger_idle(db)

    def try_freeze_idle_for_maintenance(self, token):
        """Acquire the existing local admission gate only when the ledger is idle.

        This is the executor-side primitive, not node-wide backup authority.
        Never take over an existing freeze (even with a repeated token),
        cancel jobs, discard cleanup evidence or automatically release a gate.
        """
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM job_admission_gate").fetchone():
                return False
            # Unknown receipts require independent live drain evidence.
            if not self._maintenance_ledger_idle(db):
                return False
            db.execute("INSERT INTO job_admission_gate VALUES (1,?)", (token,))
            return True

    def freeze_admission(self, token):
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT token FROM job_admission_gate").fetchone()
            if row is not None and row["token"] != token:
                raise RuntimeError("executor already frozen; recovery required")
            db.execute("INSERT OR IGNORE INTO job_admission_gate VALUES (1,?)", (token,))

    @staticmethod
    def _identity_history_empty(db):
        return not any(db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()
                       for table in ("jobs","job_tombstones","job_cleanup","job_runtime_profile",
                                     "periodic_health_jobs","health_probe_jobs",
                                     "periodic_health_clock","periodic_health_priority"))

    def identity_history_empty(self):
        # Advisory preflight only; freeze repeats this check under the writer lock.
        with self.connection() as db:
            db.execute("BEGIN")
            return self._identity_history_empty(db)

    def freeze_empty_identity(self, token):
        """Freeze an identity only if no request IDs would become inaccessible."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT token FROM job_admission_gate").fetchone()
            if owner is not None and owner["token"] != token:
                raise RuntimeError("executor already frozen; recovery required")
            if not self._identity_history_empty(db):
                raise RuntimeError("identity ledger has retained receipts; migration required")
            db.execute("INSERT OR IGNORE INTO job_admission_gate VALUES (1,?)", (token,))

    def identity_transition_status(self, token):
        """Snapshot only under a durable freeze; retained IDs forbid blind migration."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT token FROM job_admission_gate").fetchone()
            if owner is None or owner["token"] != token:
                raise RuntimeError("executor freeze ownership mismatch")
            jobs = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
            tombstones = db.execute("SELECT count(*) FROM job_tombstones").fetchone()[0]
            cleanup = db.execute("SELECT count(*) FROM job_cleanup").fetchone()[0]
            profiles = db.execute("SELECT count(*) FROM job_runtime_profile").fetchone()[0]
            return {"jobs":jobs,"tombstones":tombstones,"cleanup":cleanup,
                    "profile_bindings":profiles,
                    "empty_identity_ledger":self._identity_history_empty(db)}

    def profile_transition_status(self, token):
        """Inspect bindings under the owned fence; drain separately proves cleanup.

        A node's durable terminal unknown is preserved as unknown. It must
        not be mistaken for a confirmed gateway receipt or a live job.
        """
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT token FROM job_admission_gate").fetchone()
            if owner is None or owner["token"] != token:
                raise RuntimeError("executor freeze ownership mismatch")
            profiles = db.execute("SELECT count(*) FROM job_runtime_profile").fetchone()[0]
            unresolved = db.execute("""SELECT count(*) FROM job_runtime_profile p
                LEFT JOIN jobs j ON j.id=p.id
                LEFT JOIN job_tombstones t ON t.id=p.id
                WHERE p.transition_allowed<>0 OR p.seconds NOT IN (300,900)
                OR (j.id IS NULL AND t.id IS NULL)
                OR (j.id IS NOT NULL AND t.id IS NOT NULL)
                OR coalesce(j.status,t.status,'unknown') NOT IN
                    ('succeeded','failed','cancelled','timed_out','unknown')
                OR EXISTS (SELECT 1 FROM job_cleanup c WHERE c.id=p.id)""").fetchone()[0]
            enlarged = db.execute("SELECT count(*) FROM job_runtime_profile WHERE memory_max_bytes>134217728").fetchone()[0]
            return {"profile_bindings": profiles, "unresolved_profile_bindings": unresolved,
                    "memory_profile_bindings": enlarged}

    def thaw_admission(self, token):
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
            pending = db.execute("SELECT 1 FROM job_cleanup LIMIT 1").fetchone()
            if active or pending:
                raise RuntimeError("executor not drained")
            if db.execute("DELETE FROM job_admission_gate WHERE token=?", (token,)).rowcount != 1:
                raise RuntimeError("executor freeze ownership mismatch")

    def drain_step(self, token):
        validate_request_id(token)
        with self.connection() as db:
            row = db.execute("SELECT token FROM job_admission_gate").fetchone()
            if row is None or row["token"] != token:
                raise RuntimeError("executor freeze ownership mismatch")
            ids = [row[0] for row in db.execute(
                "SELECT id FROM jobs WHERE status IN ('queued','running') ORDER BY created_at,id LIMIT 2")]
        # At most two bounded probes; never cancel or rerun a job to drain it.
        for job_id in ids:
            self.result(job_id)
        return self.rollback_ready()

    def drain_budget(self):
        """Snapshot after freeze; never allow a new job to enlarge the budget."""
        with self.connection() as db:
            maximum = db.execute(
                "SELECT max(coalesce(r.seconds,60)) FROM jobs j "
                "LEFT JOIN job_runtime_profile r ON r.id=j.id "
                "WHERE j.status IN ('queued','running')").fetchone()[0]
        return runtime_drain_budget(maximum if maximum is not None else 60)

    def runtime_profile_binding(self, job_id):
        validate_request_id(job_id)
        with self.connection() as db:
            row = db.execute("SELECT seconds FROM job_runtime_profile WHERE id=?", (job_id,)).fetchone()
        return row["seconds"] if row is not None else None

    def runtime_memory_binding(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT memory_max_bytes FROM job_runtime_profile WHERE id=?", (validate_request_id(job_id),)).fetchone()
        return row[0] if row is not None else None

    def rollback_ready(self):
        """Read-only snapshot; caller must separately quiesce all admissions."""
        with self.connection() as db:
            active = db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            pending = db.execute("SELECT count(*) FROM job_cleanup").fetchone()[0]
        return {"ready": active == 0 and pending == 0, "active": active,
                "cleanup_records": pending}

    def result(self, job_id, cursor=0):
        if type(cursor) is not int or not 0 <= cursor <= MAX_OUTPUT:
            raise ValueError("invalid cursor")
        try:
            row = self.row(job_id)
        except ValueError as exc:
            if str(exc) != "job not found":
                raise
            with self.connection() as db:
                old = db.execute("SELECT node,status FROM job_tombstones WHERE id=?", (job_id,)).fetchone()
            if old is None:
                raise
            return {"schema": 1, "request_id": job_id, "node": old["node"],
                    "status": old["status"], "stdout": "", "stderr": "", "truncated": True,
                    "cursor": None, "exit_code": None, "started_at": None, "finished_at": None,
                    "result_available": False, "reason": "result_expired"}
        # A worker killed before its terminal transaction must not appear to run
        # indefinitely simply because there is spare capacity. Never probe a fresh
        # reservation; managed cleanup may prove a reboot before the margin.
        if row["status"] in ("queued", "running"):
            stale = _is_stale(row)
            if stale:
                self.reconcile(job_id)
                row = self.row(job_id)
            elif row["status"] == "running":
                # A failed/no-op finalization leaves the first read a valid
                # snapshot. Avoid a third connection on active polling.
                if self.finalize_cleanup(job_id):
                    row = self.row(job_id)
        output = row["output"]
        chunk = output[cursor:cursor + DEFAULT_LIMITS["max_output_chunk_bytes"]]
        active = row["status"] in ("queued", "running")
        # A page or snapshot can split a UTF-8 sequence. Retain the incomplete
        # suffix at the same byte offset until the next poll can decode it.
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        text = decoder.decode(chunk, final=not active and cursor + len(chunk) >= len(output))
        next_cursor = cursor + len(chunk) - len(decoder.getstate()[0])
        more = cursor + len(chunk) < len(output)
        progress = {"progress": {"resume_cursor": next_cursor,
                                 "available_bytes": len(output),
                                 "cancel_requested": bool(row["cancel_requested"])}} if active else {}
        return {"schema": 1, "request_id": job_id, "node": row["node"], **progress,
                "status": row["status"], "stdout": text,
                "stderr": row["launch_diagnostic"], "truncated": bool(row["truncated"]),
                "cursor": str(next_cursor) if more else None,
                "exit_code": row["exit_code"], "started_at": row["started_at"],
                "finished_at": row["finished_at"]}

    def cancel(self, job_id, *, execute=subprocess.run):
        require_account()
        row = self.row(job_id)
        if row["status"] in ("succeeded", "failed", "cancelled", "timed_out", "unknown"):
            return row["status"]
        with self.connection() as db:
            # Cancellation after the command outcome is staged cannot rewrite
            # that outcome; it only waits for the already-running unit cleanup.
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND status IN ('queued','running') "
                       "AND NOT EXISTS (SELECT 1 FROM job_cleanup WHERE id=? AND outcome IS NOT NULL)",
                       (job_id, job_id))
            staged = db.execute("SELECT 1 FROM job_cleanup WHERE id=? AND outcome IS NOT NULL",
                                (job_id,)).fetchone()
        if staged:
            self.finalize_cleanup(job_id)
            state = self.row(job_id)["status"]
            return "cancel_requested" if state == "running" else state
        state = self.row(job_id)["status"]
        if state not in ("queued", "running"):
            return state
        try:
            execute(["systemctl", "--user", "kill", "--kill-whom=main",
                     "--signal=SIGUSR1", unit_name(job_id)],
                    check=True, capture_output=True, timeout=UNIT_PROBE_SECONDS, env=user_manager_env())
        except (OSError, subprocess.SubprocessError, RuntimeError):
            # Do not claim successful cancellation if service-manager kill fails.
            return "cancel_requested"
        return "cancel_requested"

    def reconcile(self, job_id, *, execute=subprocess.run):
        """Classify lost units after executor restart; never automatically rerun."""
        row = self.row(job_id)
        if row["status"] not in ("queued", "running"):
            return row["status"]
        if self.cleanup_record(job_id) is not None:
            # Never let the legacy ActiveState probe finalize a managed job.
            stale = _is_stale(row)
            self.finalize_cleanup(job_id, allow_unknown=stale)
            return self.row(job_id)["status"]
        # Explicit status/reconcile calls must also respect a long queued
        # reservation; the legacy trigger protects it from older processes.
        if row["runtime_seconds"] is not None and not _is_stale(row):
            return row["status"]
        try:
            p = execute(["systemctl", "--user", "show", unit_name(job_id),
                         "--property=ActiveState", "--value"],
                        capture_output=True, text=True, check=True, timeout=UNIT_PROBE_SECONDS,
                        env=user_manager_env())
            inactive = p.stdout.strip() in ("inactive", "failed")
        except (OSError, subprocess.SubprocessError, RuntimeError):
            # Transport/user manager unavailable: preserve current state.
            return row["status"]
        if not inactive:
            return row["status"]
        # A queued, cancelled reservation cannot claim execution: the worker
        # atomically requires cancel_requested=0. Preserve that proven case.
        # For a running job, inactivity + cancellation intent cannot prove
        # which terminal outcome occurred before receipt loss.
        final = ("cancelled" if row["status"] == "queued"
                 and row["started_at"] is None and row["cancel_requested"]
                 else "unknown")
        # A concurrent claim or terminal commit must not be overwritten.
        with self.connection(observe=True) as db:
            db.execute("BEGIN IMMEDIATE")
            _permit_profile_transition(db, job_id, True)
            db.execute("UPDATE jobs SET status=?, finished_at=? "
                       "WHERE id=? AND status=? AND started_at IS ? "
                       "AND NOT EXISTS (SELECT 1 FROM job_cleanup WHERE id=?)",
                       (final, utcnow(), job_id, row["status"], row["started_at"], job_id))
            _permit_profile_transition(db, job_id, False)
        return self.row(job_id)["status"]


def _leader_exited(process):
    """Observe Linux child exit without reaping (keep its PID reserved)."""
    return os.waitid(os.P_PID, process.pid,
                     os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def _kill_group_and_wait(process):
    # Signal while the unreaped leader still reserves the process-group ID.
    # A leader exit is NOT evidence that its descendants have exited.
    _signal_group(process, signal.SIGKILL)
    return process.wait(timeout=2)


def _stop_group(process):
    # The child has a new session, and systemd remains the cgroup backstop.
    _signal_group(process, signal.SIGTERM)
    deadline = time.monotonic() + 2
    while not _leader_exited(process):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))
    # Always kill remaining group members, including TERM-ignoring children
    # whose leader exited during the grace period. Reap the leader afterwards.
    _kill_group_and_wait(process)


def _save_outcome(jobs, job_id, state, code, output, truncated, *, managed):
    with jobs.connection(observe=True) as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT cancel_requested,status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if item["status"] != "running":
            return
        if item["cancel_requested"]:
            state, code = "cancelled", None
        validate_transition("running", state)
        if managed:
            changed = db.execute(
                "UPDATE job_cleanup SET outcome=?, exit_code=?, output=?, truncated=? "
                "WHERE id=? AND outcome IS NULL",
                (state, code, bytes(output), int(truncated), job_id)).rowcount
            if changed != 1:
                raise RuntimeError("job cleanup binding unavailable")
        else:
            # Direct in-process worker fixtures only; the CLI always requires
            # a bound systemd cgroup before running commands.
            db.execute("UPDATE jobs SET status=?, finished_at=?, exit_code=?, output=?, truncated=? WHERE id=? AND status='running'",
                       (state, utcnow(), code, bytes(output), int(truncated), job_id))


def worker(database, job_id, *, managed=False):
    require_account()
    jobs = Jobs(database)
    row = jobs.row(job_id)
    if row["status"] != "queued":
        return 1
    if row["runtime_seconds"] is not None and not managed:
        raise RuntimeError("experimental runtime requires managed cgroup")
    budget = _runtime_seconds(row)
    binding = _capture_cgroup(job_id) if managed else None
    profiled = row["runtime_seconds"] is not None
    with jobs.connection(observe=True) as db:
        db.execute("BEGIN IMMEDIATE")
        if profiled:
            _permit_profile_transition(db, job_id, True)
        updated = db.execute("UPDATE jobs SET status='running', started_at=?, launch_diagnostic='' WHERE id=? AND status='queued' AND cancel_requested=0",
                             (utcnow(), job_id)).rowcount
        if not updated:
            # A job cancelled before starting must never execute.
            db.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE id=? AND status='queued' AND cancel_requested=1",
                       (utcnow(), job_id))
            if profiled:
                _permit_profile_transition(db, job_id, False)
            return 0
        if binding is not None:
            db.execute("INSERT INTO job_cleanup (id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       (job_id, *binding))
        if profiled:
            _permit_profile_transition(db, job_id, False)
    # Capture into a bounded spool. No command output enters the service journal.
    if _is_stale(row):
        _save_outcome(jobs, job_id, "failed", None, b"queue_deadline_exceeded", False, managed=managed)
        return 1
    if profiled and not _memory_matches(binding[0], job_id, row["bound_bytes"]):
        _save_outcome(jobs, job_id, "failed", None, b"memory_limit_unverified", False, managed=True)
        return 1
    output = bytearray()
    truncated = False
    try:
        process = subprocess.Popen(["/bin/sh", "-c", row["command"]],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True,
                                   env=command_environment(pwd.getpwuid(os.geteuid()).pw_name))
    except OSError:
        _save_outcome(jobs, job_id, "failed", None, b"", False, managed=managed)
        return 1
    sel = None
    try:
        # readline can grow unbounded on no-newline output. Use bounded reads.
        import selectors
        sel = selectors.DefaultSelector()
        sel.register(process.stdout, selectors.EVENT_READ)
        started = time.monotonic()
        deadline = started + budget
        next_snapshot = started + 1
        published = (0, False)
        expired = False
        cancelled = False
        pipe_open = True
        while True:
            # The cancel caller persists intent before notifying this worker.
            # Never kill the worker itself: it must record the terminal state.
            if jobs.cancellation_requested(job_id):
                cancelled = True
                _stop_group(process)
                break
            if time.monotonic() >= deadline:
                expired = True
                _stop_group(process)
                break
            now = time.monotonic()
            if now >= next_snapshot and (len(output), truncated) != published:
                if jobs.checkpoint_output(job_id, output, truncated):
                    published = (len(output), truncated)
                # Bound write amplification on flash as the retained prefix grows.
                next_snapshot = now + 1 + len(output) // 65536
                continue
            # EOF is independent of exit. Keep enforcing the same deadline and
            # cancellation after stdout closes, without a busy loop.
            if not pipe_open and _leader_exited(process):
                break
            interval = min(0.25, max(0, deadline - time.monotonic()))
            if not pipe_open:
                time.sleep(interval)
                continue
            if sel.select(timeout=interval):
                data = os.read(process.stdout.fileno(), 8192)
                if not data:
                    sel.unregister(process.stdout)
                    pipe_open = False
                    continue
                remaining = MAX_OUTPUT - len(output)
                output.extend(data[:remaining])
                truncated |= len(data) > remaining
        if expired:
            state = "timed_out"
            code = None
        elif cancelled:
            state = "cancelled"
            code = None
        else:
            code = _kill_group_and_wait(process)
            state = "succeeded" if code == 0 else "failed"
    except (OSError, subprocess.SubprocessError):
        if process.returncode is None:
            _stop_group(process)
        state, code = "failed", None
    finally:
        if sel is not None:
            sel.close()
        process.stdout.close()
    _save_outcome(jobs, job_id, state, code, output, truncated, managed=managed)
    return 0


def _run_managed(database, job_id):
    # SIGUSR1 is a wake-up hint; cancellation remains durable and polled.
    signal.signal(signal.SIGUSR1, lambda _signum, _frame: None)
    return worker(database, job_id, managed=True)


def main():
    # systemd emits exactly this canonical form. Keep general CLI parsing
    # (including help, alternate ordering and errors) unchanged.
    argv = sys.argv[1:]
    if (len(argv) == 4 and argv[0] == "--database" and
            os.path.isabs(argv[1]) and argv[2] == "--run"):
        validate_request_id(argv[3])
        return _run_managed(argv[1], argv[3])
    import argparse
    p = argparse.ArgumentParser(description="Local-only configured-user worker; no MCP endpoint")
    p.add_argument("--database", default=None)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--run")
    group.add_argument("--status")
    group.add_argument("--cancel")
    group.add_argument("--cleanup-check")
    group.add_argument("--rollback-ready", action="store_true")
    args = p.parse_args()
    if args.run:
        return _run_managed(args.database, args.run)
    jobs = Jobs(args.database)
    if args.rollback_ready:
        require_account()
        readiness = jobs.rollback_ready()
        print(json.dumps(readiness, sort_keys=True))
        return 0 if readiness["ready"] else 1
    if args.cleanup_check:
        require_account()
        print(json.dumps(jobs.cleanup_recovery(args.cleanup_check), sort_keys=True))
    elif args.cancel:
        print(jobs.cancel(args.cancel))
    else:
        jobs.reconcile(args.status)
        print(json.dumps(jobs.result(args.status), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
