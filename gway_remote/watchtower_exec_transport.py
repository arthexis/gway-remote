"""M3 B2b-2: dormant Watchtower request ledger and pinned SSH transport.

No MCP tool is registered here. No SSH credential is generated or installed.
A future B2b-3 authorization layer must approve every submit/result/cancel
before calling this private adapter.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
from .exec_sqlite_schema import ensure_schema
from .gateway_request_ownership import (
    canonical_periodic_nodes, is_scoped_periodic_id, migrate as migrate_request_ownership,
    owner_kind, periodic_nodes, seal_periodic_inventory,
)
import stat
import subprocess
import time

from .node_exec_contract import (validate_command, RELAY_ONLY_NODE, validate_abb_relay_request,
    PROFILE_PROTOCOL_VERSION, PROFILE_RPC_SECONDS, experimental_runtime_seconds,
    DEFAULT_MEMORY_BYTES, MEMORY_PROFILE_VERSION, profile_wire_fields, validate_profile_memory)
from .node_exec_worker import validate_request_id

DEFAULT_LEDGER = Path("/var/lib/gway-mcp-exec/requests.sqlite3")
MAX_RECORDS = 100000
HEX_SHA256 = re.compile(r"[0-9a-f]{64}")
ACTIVE_STATES = frozenset({"reserved", "dispatching", "dispatched", "uncertain"})
WATCHTOWER_PROFILE_LEDGER_VERSION = 3
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "timed_out", "unknown"})
ALL_STATES = ACTIVE_STATES | TERMINAL_STATES


class LegacyTransitionBlocked(RuntimeError):
    """Drain counters read in the same transaction that refused the freeze."""

    def __init__(self, report):
        super().__init__("gateway transition evidence incomplete")
        self.report = report


class TransitionOwnershipMismatch(RuntimeError):
    """A different transition owns the gateway fence."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _parse_expiry(value):
    if type(value) is not str:
        raise ValueError("missing expiry")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid expiry") from None
    if dt.tzinfo is None or dt <= datetime.now(timezone.utc):
        raise ValueError("expired request")
    return value


def _digest(node, command, principal, host_key, profile=None, memory_max_bytes=None):
    binding = [node, command, principal, host_key]
    if profile is not None:
        seconds = experimental_runtime_seconds(profile)
        memory = DEFAULT_MEMORY_BYTES if memory_max_bytes is None else memory_max_bytes
        validate_profile_memory(seconds, memory)
        if memory == DEFAULT_MEMORY_BYTES:
            binding.extend([PROFILE_PROTOCOL_VERSION, profile, seconds])
        else:
            binding.extend([MEMORY_PROFILE_VERSION, profile, seconds, memory])
    elif memory_max_bytes is not None:
        raise ValueError("memory budget requires profile")
    data = json.dumps(binding,
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _migrate_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS requests (
        request_id TEXT PRIMARY KEY,
        node TEXT NOT NULL,
        principal TEXT NOT NULL,
        host_key_sha256 TEXT NOT NULL,
        command_sha256 TEXT NOT NULL,
        command TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        state TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    # Advisory evidence only: independent of dispatch claims and state transitions.
    db.execute("""CREATE TABLE IF NOT EXISTS execution_failure_receipts (
        request_id TEXT NOT NULL, principal TEXT NOT NULL,
        stage TEXT NOT NULL, outcome TEXT NOT NULL, observed_at REAL NOT NULL,
        PRIMARY KEY(request_id,principal)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS request_admission_gate (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_admission_closed
        BEFORE INSERT ON requests
        WHEN EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'gateway admission closed'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_dispatch_closed
        BEFORE UPDATE OF state ON requests
        WHEN OLD.state='reserved' AND NEW.state='dispatching'
        AND EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'gateway dispatch closed'); END""")
    # Periodic probes bypass ordinary requests but share this ledger.
    # Install the fence before an old timer process can claim another slot.
    db.execute("""CREATE TABLE IF NOT EXISTS periodic_health_receipts (
        node TEXT NOT NULL, slot INTEGER NOT NULL, request_id TEXT UNIQUE NOT NULL,
        host_key_sha256 TEXT NOT NULL, state TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(node,slot))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS periodic_admission_closed
        BEFORE INSERT ON periodic_health_receipts
        WHEN EXISTS (SELECT 1 FROM request_admission_gate)
        BEGIN SELECT RAISE(ABORT, 'periodic admission closed'); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS request_runtime_profile (
        request_id TEXT PRIMARY KEY, profile TEXT NOT NULL,
        seconds INTEGER NOT NULL CHECK(seconds IN (300,900)),
        dispatch_allowed INTEGER NOT NULL DEFAULT 0 CHECK(dispatch_allowed IN (0,1))
    )""")
    if "memory_max_bytes" not in {row[1] for row in db.execute("PRAGMA table_info(request_runtime_profile)")}:
        db.execute("ALTER TABLE request_runtime_profile ADD COLUMN memory_max_bytes INTEGER NOT NULL DEFAULT 134217728 CHECK(memory_max_bytes=134217728 OR (seconds=300 AND memory_max_bytes=536870912) OR (seconds=900 AND memory_max_bytes=1073741824))")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_runtime_memory_immutable
        BEFORE UPDATE OF memory_max_bytes ON request_runtime_profile
        BEGIN SELECT RAISE(ABORT, 'runtime memory immutable'); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS request_runtime_rejection (
        request_id TEXT PRIMARY KEY,
        reason TEXT NOT NULL CHECK(reason='capacity_or_admission')
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS request_runtime_expiry (
        request_id TEXT PRIMARY KEY,
        reason TEXT NOT NULL CHECK(reason='dispatch_deadline_exhausted')
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_runtime_immutable
        BEFORE UPDATE OF profile,seconds ON request_runtime_profile
        BEGIN SELECT RAISE(ABORT, 'runtime profile immutable'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_runtime_dispatch_guard
        BEFORE UPDATE OF state ON requests
        WHEN OLD.state='reserved' AND NEW.state='dispatching'
        AND EXISTS (SELECT 1 FROM request_runtime_profile WHERE request_id=OLD.request_id AND dispatch_allowed=0)
        BEGIN SELECT RAISE(ABORT, 'profile-aware relay required'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS request_runtime_terminal_guard
        BEFORE UPDATE OF state ON requests
        WHEN NEW.state IN ('succeeded','failed','cancelled','timed_out','unknown')
        AND NEW.state<>OLD.state
        AND EXISTS (SELECT 1 FROM request_runtime_profile WHERE request_id=OLD.request_id AND dispatch_allowed=0)
        BEGIN SELECT RAISE(ABORT, 'profile-aware receipt required'); END""")

    migrate_request_ownership(db)


class RequestLedger:
    """Crash-safe one-time dispatch claims. Never re-dispatch uncertain jobs."""

    def __init__(self, path=DEFAULT_LEDGER, *, timer_nodes=None):
        self.path = Path(path)
        self._check_path()
        self.timer_nodes = None if timer_nodes is None else canonical_periodic_nodes(timer_nodes)


    def _check_path(self):
        info = self.path.parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or (info.st_mode & 0o077)):
            raise PermissionError("Watchtower execution ledger parent must be private")
        if self.path.is_symlink():
            raise PermissionError("ledger cannot be a symlink")

    @contextmanager
    def connection(self, *, timeout=10):
        self._check_path()
        if self.path.exists():
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise PermissionError("unsafe Watchtower ledger")
        old_mask = os.umask(0o077)
        try:
            db = sqlite3.connect(self.path, timeout=timeout)
        finally:
            os.umask(old_mask)
        db.row_factory = sqlite3.Row
        try:
            ensure_schema(db, "gateway_requests", 7, _migrate_schema)
            if self.timer_nodes is not None and periodic_nodes(db) != self.timer_nodes:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    seal_periodic_inventory(db, self.timer_nodes)
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def read_connection(self):
        """Observe committed records without schema initialization or writes."""
        self._check_path()
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise PermissionError("unsafe Watchtower ledger")
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                             uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    def freeze_admission(self, token):
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT token FROM request_admission_gate").fetchone()
            if row is not None and row["token"] != token:
                raise RuntimeError("gateway already frozen; recovery required")
            if row is None:
                db.execute("INSERT INTO request_admission_gate VALUES (1,?)", (token,))

    def freeze_for_gateway_cutover(self, token):
        """Hold all admissions across restart pending a verified handoff."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if periodic_nodes(db) is None:
                raise TransitionOwnershipMismatch("gateway periodic inventory is not sealed")
            owner = db.execute("SELECT token FROM request_admission_gate").fetchone()
            if owner is not None and owner["token"] != token:
                raise TransitionOwnershipMismatch("gateway already frozen; explicit recovery required")
            if owner is None:
                db.execute("INSERT INTO request_admission_gate VALUES (1,?)", (token,))
            hold = db.execute("SELECT token FROM request_cutover_fence").fetchone()
            if hold is None:
                db.execute("INSERT INTO request_cutover_fence VALUES (1,?)", (token,))
            elif hold["token"] != token:
                raise TransitionOwnershipMismatch("gateway cutover hold belongs to another owner")

    def freeze_for_legacy_transition(self, token, *, profile_aware=False, memory_forward=False):
        """Atomically deny unsafe rollback before changing any pointer."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("SELECT token FROM request_admission_gate").fetchone()
            if owner is not None and owner["token"] != token:
                raise TransitionOwnershipMismatch("gateway already frozen; explicit recovery required")
            if owner is None:
                db.execute("INSERT INTO request_admission_gate VALUES (1,?)", (token,))
            report = self._transition_status(db, token, profile_aware=profile_aware, memory_forward=memory_forward)
            if not report["memory_forward_ready" if memory_forward else ("profile_rollback_ready" if profile_aware else "legacy_rollback_ready")]:
                # No transition was started. Roll back the newly inserted gate.
                raise LegacyTransitionBlocked(report)
            return report

    def transition_owner_status(self, token):
        """Report only ownership, never the other owner's token."""
        validate_request_id(token)
        with self.connection() as db:
            row = db.execute("SELECT token FROM request_admission_gate").fetchone()
            if row is not None and row["token"] != token:
                raise TransitionOwnershipMismatch("gateway freeze ownership mismatch")
            return {"frozen":row is not None}

    def transition_status(self, token, *, profile_aware=False, memory_forward=False):
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._transition_status(db, token, profile_aware=profile_aware, memory_forward=memory_forward)

    @staticmethod
    def _transition_status(db, token, *, profile_aware=False, memory_forward=False):
        if memory_forward and not profile_aware:
            raise ValueError("forward memory requires profile-aware inspection")
        row = db.execute("SELECT token FROM request_admission_gate").fetchone()
        if row is None or row["token"] != token:
            raise TransitionOwnershipMismatch("gateway freeze ownership mismatch")
        inflight = db.execute("SELECT count(*) FROM requests WHERE state='dispatching'").fetchone()[0]
        profiles = db.execute("SELECT count(*) FROM request_runtime_profile").fetchone()[0]
        # A historical uncertain probe outside the node result window cannot
        # submit or retrieve a live probe. Keep the claim and its state intact.
        # One extra slot covers an already-started bounded RPC at the boundary.
        from .periodic_health_contract import current_slot, NODE_RETENTION
        cutoff = current_slot() - NODE_RETENTION - 1
        periodic = db.execute("SELECT count(*) FROM periodic_health_receipts "
                              "WHERE state IN ('uncertain','dispatched') AND slot >= ?",
                              (cutoff,)).fetchone()[0]
        report = {"dispatching":inflight,"profile_bindings":profiles,"periodic_inflight":periodic,
                  "legacy_rollback_ready":inflight==0 and profiles==0 and periodic==0}
        if profile_aware:
            # Preserve the exact historical binding. Never allow a live,
            # orphaned, malformed or temporarily dispatch-enabled binding.
            unresolved = db.execute(
                "SELECT count(*) FROM request_runtime_profile p LEFT JOIN requests r "
                "ON p.request_id=r.request_id WHERE r.state IS NULL "
                "OR r.state NOT IN ('succeeded','failed','cancelled','timed_out','unknown') "
                "OR p.dispatch_allowed != 0 OR NOT "
                "((p.profile='standard' AND p.seconds=300) OR "
                "(p.profile='extended' AND p.seconds=900))").fetchone()[0]
            report["profile_rollback_ready"] = inflight==0 and periodic==0 and unresolved==0
            if memory_forward:
                # An expired, non-replayable v2 uncertain claim need not be
                # fabricated into a terminal result merely to adopt v3.
                # Retain the exact digest, state and profile binding; refuse
                # live, malformed, orphaned or enlarged-memory claims.
                from .node_exec_contract import runtime_drain_budget
                preserved = 0
                now = datetime.now(timezone.utc)
                rows = db.execute(
                    "SELECT r.*,p.profile,p.seconds,p.memory_max_bytes FROM requests r "
                    "JOIN request_runtime_profile p ON p.request_id=r.request_id "
                    "WHERE r.state='uncertain' AND p.dispatch_allowed=0 "
                    "AND p.memory_max_bytes=?", (DEFAULT_MEMORY_BYTES,))
                for claim in rows:
                    try:
                        if experimental_runtime_seconds(claim["profile"]) != claim["seconds"]:
                            continue
                        if _digest(claim["node"], claim["command"], claim["principal"],
                                   claim["host_key_sha256"], claim["profile"]) != claim["command_sha256"]:
                            continue
                        stamps = [datetime.fromisoformat(claim[k]) for k in ("expires_at", "updated_at")]
                        if any(t.tzinfo is None or (now-t).total_seconds() <=
                               runtime_drain_budget(claim["seconds"]) for t in stamps):
                            continue
                    except (ValueError, TypeError, OverflowError):
                        continue
                    preserved += 1
                enlarged = db.execute("SELECT count(*) FROM request_runtime_profile "
                    "WHERE memory_max_bytes != ?", (DEFAULT_MEMORY_BYTES,)).fetchone()[0]
                report["uncertain_v2_preserved"] = preserved
                report["memory_forward_ready"] = (inflight==0 and periodic==0
                    and unresolved==preserved and enlarged==0)
        return report

    def thaw_admission(self, token, *, profile_aware=False, memory_forward=False):
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM request_cutover_fence").fetchone():
                raise TransitionOwnershipMismatch("verified gateway cutover required")
            report = self._transition_status(db, token, profile_aware=profile_aware, memory_forward=memory_forward)
            if not report["memory_forward_ready" if memory_forward else ("profile_rollback_ready" if profile_aware else "legacy_rollback_ready")]:
                raise RuntimeError("gateway transition evidence incomplete")
            db.execute("DELETE FROM request_admission_gate WHERE token=?", (token,))

    def reserve(self, *, request_id, node, command, principal,
                host_key_sha256, expires_at, profile=None, memory_max_bytes=None):
        validate_request_id(request_id)
        validate_command(node, command)
        if profile is not None:
            experimental_runtime_seconds(profile)
        from .periodic_health_contract import slot_for
        if slot_for(node, request_id) is not None:
            raise PermissionError("request ID reserved for periodic probe")
        if type(principal) is not str or not principal or len(principal) > 256:
            raise ValueError("invalid principal")
        if type(host_key_sha256) is not str or not HEX_SHA256.fullmatch(host_key_sha256):
            raise ValueError("invalid pinned host identity")
        identity_digest = _digest(node, command, principal, host_key_sha256, profile, memory_max_bytes)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            kind = owner_kind(db, request_id)
            if kind == "probe":
                raise PermissionError("request_id_reserved_for_health_probe")
            if kind == "periodic" or is_scoped_periodic_id(db, request_id):
                raise PermissionError("request ID reserved for periodic probe")
            existing = db.execute("SELECT * FROM requests WHERE request_id=?",
                                  (request_id,)).fetchone()
            if existing is not None:
                if (existing["node"] != node or existing["principal"] != principal
                        or existing["host_key_sha256"] != host_key_sha256
                        or existing["command_sha256"] != identity_digest
                        or existing["expires_at"] != expires_at):
                    raise ValueError("request ID reused for different binding")
                return dict(existing)
            _parse_expiry(expires_at)
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] >= MAX_RECORDS:
                raise RuntimeError("ledger full; fail closed rather than forget IDs")
            now = _now()
            db.execute("""INSERT INTO requests
                (request_id,node,principal,host_key_sha256,command_sha256,
                 command,expires_at,state,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (request_id,node,principal,host_key_sha256,identity_digest,
                 command,expires_at,"reserved",now,now))
            if profile is not None:
                db.execute("INSERT INTO request_runtime_profile (request_id,profile,seconds,memory_max_bytes) VALUES (?,?,?,?)",
                           (request_id, profile, experimental_runtime_seconds(profile), DEFAULT_MEMORY_BYTES if memory_max_bytes is None else memory_max_bytes))
            return dict(db.execute("SELECT * FROM requests WHERE request_id=?",
                                   (request_id,)).fetchone())

    def reserve_deployment(self, *, request_id, node, application, revision,
                           principal, host_key_sha256, expires_at):
        """Bind deployment IDs in the existing ledger, without shell commands."""
        from .mcp_deployment_resolver import _APP
        validate_request_id(request_id)
        if (type(application) is not str or not _APP.fullmatch(application)
                or type(revision) is not str or not re.fullmatch(r"[0-9a-f]{40}", revision)):
            raise ValueError("invalid deployment target")
        if type(node) is not str or (node != RELAY_ONLY_NODE and not re.fullmatch(r"gway-[0-9]+", node)):
            raise ValueError("invalid deployment node")
        if node == RELAY_ONLY_NODE:
            from .node_exec_contract import validate_abb_deployment_application
            validate_abb_deployment_application(application)
        if type(principal) is not str or not principal or len(principal) > 256:
            raise ValueError("invalid principal")
        if type(host_key_sha256) is not str or not HEX_SHA256.fullmatch(host_key_sha256):
            raise ValueError("invalid pinned host identity")
        binding = "deployment:" + json.dumps([application, revision], separators=(",", ":"))
        digest = _digest(node, binding, principal, host_key_sha256)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            kind = owner_kind(db, request_id)
            if kind == "probe":
                raise PermissionError("request_id_reserved_for_health_probe")
            if kind == "periodic" or is_scoped_periodic_id(db, request_id):
                raise PermissionError("request ID reserved for periodic probe")
            row = db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is not None:
                if (row["node"] != node or row["principal"] != principal
                        or row["host_key_sha256"] != host_key_sha256
                        or row["command_sha256"] != digest
                        or row["command"] != binding):
                    raise ValueError("request ID reused for different binding")
                return dict(row)
            _parse_expiry(expires_at)
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] >= MAX_RECORDS:
                raise RuntimeError("ledger full; fail closed rather than forget IDs")
            now = _now()
            db.execute("""INSERT INTO requests
                (request_id,node,principal,host_key_sha256,command_sha256,
                 command,expires_at,state,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (request_id,node,principal,host_key_sha256,digest,binding,
                 expires_at,"reserved",now,now))
            return dict(db.execute("SELECT * FROM requests WHERE request_id=?",
                                   (request_id,)).fetchone())

    def profile_binding(self, request_id):
        validate_request_id(request_id)
        with self.connection() as db:
            row = db.execute("SELECT profile,seconds,memory_max_bytes FROM request_runtime_profile WHERE request_id=?",
                             (request_id,)).fetchone()
        if row is None:
            return None
        binding = dict(row)
        if binding["memory_max_bytes"] == DEFAULT_MEMORY_BYTES:
            del binding["memory_max_bytes"]
        return binding

    def record_profile_rejection(self, request_id, profile):
        """A correlated node rejection proves that this submission did not admit."""
        validate_request_id(request_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            bound = db.execute("SELECT profile FROM request_runtime_profile WHERE request_id=?",
                               (request_id,)).fetchone()
            row = db.execute("SELECT state FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if ((bound["profile"] if bound else None) != profile or row is None
                    or row["state"] != "dispatching"):
                raise ValueError("invalid profile rejection transition")
            db.execute("INSERT INTO request_runtime_rejection VALUES (?,?)",
                       (request_id, "capacity_or_admission"))
            db.execute("UPDATE request_runtime_profile SET dispatch_allowed=1 WHERE request_id=?", (request_id,))
            db.execute("UPDATE requests SET state='failed',updated_at=? WHERE request_id=?", (_now(),request_id))
            db.execute("UPDATE request_runtime_profile SET dispatch_allowed=0 WHERE request_id=?", (request_id,))

    def profile_rejection(self, request_id):
        validate_request_id(request_id)
        with self.connection() as db:
            row = db.execute("SELECT CASE WHEN p.profile IS NULL THEN 'capacity_exhausted' ELSE r.reason END AS reason "
                             "FROM request_runtime_rejection r LEFT JOIN request_runtime_profile p USING(request_id) WHERE request_id=? "
                             "UNION ALL SELECT reason FROM request_runtime_expiry WHERE request_id=?",
                             (request_id,request_id)).fetchone()
        return row["reason"] if row is not None else None

    @staticmethod
    def _expire_reserved(db, row, deadline=None):
        """Only a reserved, never-claimed profile is eligible for expiry."""
        if row["state"] != "reserved":
            return False
        if not db.execute("SELECT 1 FROM request_runtime_profile WHERE request_id=?",
                          (row["request_id"],)).fetchone():
            return False
        wall_expired = datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc)
        if not wall_expired and (deadline is None or time.monotonic() < deadline):
            return False
        rid = row["request_id"]
        db.execute("INSERT INTO request_runtime_expiry VALUES (?,?)",
                   (rid,"dispatch_deadline_exhausted"))
        db.execute("UPDATE request_runtime_profile SET dispatch_allowed=1 WHERE request_id=?", (rid,))
        changed = db.execute("UPDATE requests SET state='failed',updated_at=? WHERE request_id=? AND state='reserved'",
                             (_now(),rid)).rowcount
        if changed != 1:
            raise RuntimeError("reservation expiry lost claim")
        db.execute("UPDATE request_runtime_profile SET dispatch_allowed=0 WHERE request_id=?", (rid,))
        return True

    def expire_profile_reservation(self, request_id, *, deadline=None):
        validate_request_id(request_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise ValueError("request not found")
            return self._expire_reserved(db, row, deadline)

    def claim_dispatch(self, request_id, *, profile=None, deadline=None):
        """Only the first caller wins; crashes leave an uncertain non-replayable claim."""
        validate_request_id(request_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM requests WHERE request_id=?",
                             (request_id,)).fetchone()
            if row is None:
                raise ValueError("request not found")
            if row["state"] != "reserved":
                return False
            bound = db.execute("SELECT profile FROM request_runtime_profile WHERE request_id=?",
                               (request_id,)).fetchone()
            if (bound["profile"] if bound is not None else None) != profile:
                raise PermissionError("runtime dispatch binding mismatch")
            if bound is not None and self._expire_reserved(db,row,deadline):
                return False
            _parse_expiry(row["expires_at"])
            if bound is not None:
                db.execute("UPDATE request_runtime_profile SET dispatch_allowed=1 WHERE request_id=?", (request_id,))
            db.execute("UPDATE requests SET state='dispatching', updated_at=? WHERE request_id=?",
                       (_now(),request_id))
            if bound is not None:
                db.execute("UPDATE request_runtime_profile SET dispatch_allowed=0 WHERE request_id=?", (request_id,))
            return True

    def mark_dispatched(self, request_id, *, confirmed):
        validate_request_id(request_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM requests WHERE request_id=?",
                             (request_id,)).fetchone()
            # A result poll can win the race with the submit acknowledgement.
            # Neither a delayed ack nor a transport error may demote its proof.
            if row and (row["state"] == "dispatched" or row["state"] in TERMINAL_STATES):
                return
            if row is None or row["state"] != "dispatching":
                raise ValueError("invalid dispatch transition")
            db.execute("UPDATE requests SET state=?, updated_at=? WHERE request_id=?",
                       ("dispatched" if confirmed else "uncertain", _now(), request_id))

    def reconcile_active(self, request_id, *, profile=None):
        """A bound worker result proves delivery even if the submit reply was lost."""
        validate_request_id(request_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state,profile FROM requests LEFT JOIN request_runtime_profile "
                "USING(request_id) WHERE request_id=?", (request_id,)).fetchone()
            if row is None or row["profile"] != profile or row["state"] == "reserved":
                raise ValueError("unbound worker observation")
            if row["state"] in ("dispatching", "uncertain"):
                db.execute("UPDATE requests SET state='dispatched',updated_at=? WHERE request_id=?",
                           (_now(), request_id))
                return "dispatched"
            return row["state"]

    def record_result_state(self, request_id, state, *, profile=None):
        """Persist terminal node result; uncertain jobs may be reconciled."""
        validate_request_id(request_id)
        if state not in TERMINAL_STATES:
            raise ValueError("invalid terminal state")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM requests WHERE request_id=?",
                             (request_id,)).fetchone()
            if row is None or row["state"] == "reserved":
                raise ValueError("request never dispatched")
            if row["state"] in TERMINAL_STATES and row["state"] != state:
                raise ValueError("conflicting terminal state")
            bound = db.execute("SELECT profile FROM request_runtime_profile WHERE request_id=?",
                               (request_id,)).fetchone()
            if (bound["profile"] if bound is not None else None) != profile:
                raise PermissionError("runtime receipt binding mismatch")
            if row["state"] != state:
                if bound is not None:
                    db.execute("UPDATE request_runtime_profile SET dispatch_allowed=1 WHERE request_id=?", (request_id,))
                db.execute("UPDATE requests SET state=?, updated_at=? WHERE request_id=?",
                           (state, _now(), request_id))
                if bound is not None:
                    db.execute("UPDATE request_runtime_profile SET dispatch_allowed=0 WHERE request_id=?", (request_id,))

    def get(self, request_id):
        validate_request_id(request_id)
        with self.connection() as db:
            row = db.execute("SELECT * FROM requests WHERE request_id=?",
                             (request_id,)).fetchone()
        if row is None:
            raise ValueError("request not found")
        return dict(row)


@dataclass(frozen=True)
class PinnedNode:
    """Resolved exclusively from trusted Watchtower enrollment, never an RPC argument."""
    node: str
    wireguard_address: str
    ssh_host_alias: str
    known_hosts: Path
    identity_file: Path
    host_key_sha256: str
    remote_user: str
    windows_providers: bool = False

    def __post_init__(self):
        if type(self.windows_providers) is not bool:
            raise ValueError("invalid Windows transport policy")
        if self.windows_providers:
            from .wireguard_enrollment_contract import DEVICE
            if (type(self.node) is not str or not DEVICE.fullmatch(self.node)
                    or len(self.node) > 15 or self.node == RELAY_ONLY_NODE
                    or re.fullmatch(r"gway-[0-9]+", self.node)):
                raise ValueError("invalid Windows provider node")
        else:
            validate_command(self.node, "true")
        try:
            address = ipaddress.ip_address(self.wireguard_address)
            if address.version != 4 or address not in ipaddress.ip_network("10.0.0.0/8"):
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("invalid enrolled WireGuard endpoint") from None
        if (type(self.ssh_host_alias) is not str
                or not re.fullmatch(r"[a-z0-9-]{1,64}", self.ssh_host_alias)):
            raise ValueError("invalid host alias")
        if not HEX_SHA256.fullmatch(self.host_key_sha256):
            raise ValueError("invalid enrolled host key")
        if type(self.remote_user) is not str or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", self.remote_user):
            raise ValueError("invalid SSH principal")
        for path in (self.known_hosts, self.identity_file):
            info = Path(path).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("unsafe private SSH material")
        # Verify the pinned public key itself, not just a configurable host alias.
        lines = Path(self.known_hosts).read_text(encoding="ascii").splitlines()
        matches = [line.split() for line in lines
                   if line.strip() and not line.lstrip().startswith("#")
                   and line.split()[0] == self.ssh_host_alias]
        if len(matches) != 1 or len(matches[0]) < 3:
            raise ValueError("missing or ambiguous pinned SSH host key")
        if self.windows_providers:
            # OpenSSH also accepts wildcard and hashed host entries. Keep
            # Windows pins in single-key files so only the verified key fits.
            entries = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
            if (len(entries) != 1 or matches[0][1] != "ssh-ed25519"
                    or self.ssh_host_alias != self.node
                    or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(self.known_hosts))):
                raise ValueError("dedicated Windows SSH host pin required")
        algorithm, encoded = matches[0][1:3]
        if algorithm not in {"ssh-ed25519","ecdsa-sha2-nistp256","rsa-sha2-512","ssh-rsa"}:
            raise ValueError("unsupported SSH host key")
        try:
            fingerprint = hashlib.sha256(base64.b64decode(encoded, validate=True)).hexdigest()
        except (ValueError, TypeError):
            raise ValueError("invalid known_hosts key") from None
        if fingerprint != self.host_key_sha256:
            raise ValueError("host key fingerprint mismatch")


class WindowsDeliveryUncertain(OSError):
    """A Windows execute request was attempted without a verified reply."""


class SSHTransportFailure(OSError):
    """Typed transport failure; delivery of a submit remains uncertain."""

    stage = "ssh_transport"


class SSHTransport:
    """No shell command from clients is included in SSH argv or host selection."""

    def __init__(self, node: PinnedNode, *, run=subprocess.run):
        self.node = node
        self._run = run

    def invoke(self, payload, *, deadline=None):
        windows = getattr(self.node, "windows_providers", False) is True
        if windows:
            from .native_receiver import validate_route
            validate_route(payload, self.node.node)
        from .node_exec_internal_wire import COORDINATION_OPS
        if type(payload) is not dict or payload.get("operation") not in {"power_summary","periodic_health_submit","periodic_health_result","submit","result","runtime_profiles","submit_profile","result_profile","cancel_profile","health_probe_submit","health_probe_result","cancel","limits","lcd_sound_event","provider_list","provider_select","provider_select_tool","provider_call","provider_read","provider_owner_read","provider_owner_execute","file_read","file_upload","deployment_discovery","deployment_preview","deployment_status","deployment_run","workspace_inspect","feed_provision_status","feed_provision_install","probe_provision_status","probe_renewal_status","probe_provision_install","probe_provision_replace","observer_provision_status","observer_provision_install"} | set(COORDINATION_OPS):
            raise ValueError("invalid node operation")
        fields = {"power_summary":{"operation","node","request_id"},
                  "periodic_health_submit":{"operation","node","request_id"},
                  "periodic_health_result":{"operation","node","request_id"},"probe_provision_status":{"operation","node","request_id"},
                  "probe_renewal_status":{"operation","node","request_id"},
                  "probe_provision_install":{"operation","node","request_id","credential"},
                  "probe_provision_replace":{"operation","node","request_id","credential","expected_parent"},
                  "observer_provision_status":{"operation","node","request_id"},
                  "observer_provision_install":{"operation","node","request_id","credential"},
                  "feed_provision_status":{"operation","node","request_id"},
                  "feed_provision_install":{"operation","node","request_id","principal","credential"},
                  "submit":{"operation","node","request_id","command"},
                  "runtime_profiles":{"operation","node","request_id"},
                  "submit_profile":{"operation","node","request_id","command","profile","runtime_seconds","profile_version"},
                  "result_profile":{"operation","node","request_id","cursor","runtime_seconds","profile_version"},
                  "cancel_profile":{"operation","node","request_id","runtime_seconds","profile_version"},
                  "health_probe_submit":{"operation","node","request_id"},
                  "health_probe_result":{"operation","node","request_id"},
                  "lcd_sound_event":{"operation","node","request_id","event"},
                  "result":{"operation","node","request_id","cursor"},
                  "cancel":{"operation","node","request_id"},
                   "limits":{"operation","node","request_id"},
                  "provider_list":{"operation","node","request_id"},
                  "provider_select":{"operation","node","request_id","providers"},
                  "provider_select_tool":{"operation","node","request_id","providers","tool"},
                  "provider_call":{"operation","node","request_id","provider","tool","arguments"},
                  "provider_read":{"operation","node","request_id","provider","tool","arguments"},
                  "file_upload":{"operation","node","request_id","key","upload"},
                  "file_read":{"operation","node","request_id","filename","offset"},
                  "workspace_inspect":{"operation","node","request_id","repository"},
                  "deployment_discovery":{"operation","node","request_id"},
                  "deployment_preview":{"operation","node","request_id","application"},
                  "deployment_status":{"operation","node","request_id","application"},
                  "deployment_run":{"operation","node","request_id","application","expected_revision"}}
        fields.update(COORDINATION_OPS)
        from .mcp_owner_bound_wire import OPS, FIELDS, validate
        for operation in OPS:
            fields[operation] = FIELDS
        if payload["operation"] in OPS:
            validate(payload, self.node.node)
        actual_fields = set(payload)
        expected_fields = fields[payload["operation"]]
        if payload["operation"] in ("submit_profile", "result_profile", "cancel_profile") and payload.get("profile_version") == MEMORY_PROFILE_VERSION:
            expected_fields = expected_fields | {"memory_max_bytes"}
        # Scoped legacy SSH messages are not accepted.
        if actual_fields != expected_fields:
            raise ValueError("unexpected transport arguments")
        if payload["operation"] == "deployment_run" and (type(payload["expected_revision"]) is not str or not re.fullmatch(r"[0-9a-f]{40}", payload["expected_revision"])):
            raise ValueError("invalid expected deployment revision")
        if payload.get("node") != self.node.node:
            raise ValueError("wrong pinned node")
        if self.node.node == RELAY_ONLY_NODE:
            validate_abb_relay_request(payload)
        validate_request_id(payload.get("request_id"))
        if payload['operation'] in ('power_summary','health_probe_submit','health_probe_result','probe_provision_status','probe_renewal_status','probe_provision_install','probe_provision_replace','observer_provision_status','observer_provision_install') and self.node.node != 'gway-001':
            raise PermissionError('probe_node_denied')
        if payload["operation"] in ("periodic_health_submit", "periodic_health_result"):
            from .periodic_health_contract import validate_probe
            validate_probe(self.node.node, payload["request_id"], submit=payload["operation"] == "periodic_health_submit")
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > (65536 if payload["operation"] in ("file_upload", "provider_call", "provider_read", "provider_owner_read", "provider_owner_execute") else 8192):
            raise ValueError("transport request too large")
        # Forced-command key on node must ignore all SSH_ORIGINAL_COMMAND values.
        argv = ["ssh","-F","/dev/null","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
                "-o","IdentitiesOnly=yes","-o","ProxyCommand=none",
                "-o","ClearAllForwardings=yes","-o","PermitLocalCommand=no",
                "-o","ConnectTimeout=5","-o","ConnectionAttempts=1",
                "-o","UserKnownHostsFile=" + str(self.node.known_hosts),
                "-o","HostKeyAlias=" + self.node.ssh_host_alias,
                "-i",str(self.node.identity_file),
                "-l",self.node.remote_user,
                self.node.wireguard_address, "gway-exec-protocol-v1"]
        if windows:
            argv[1:1] = ["-o", "GlobalKnownHostsFile=none", "-o", "UpdateHostKeys=no",
                         "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "ForwardAgent=no",
                         "-o", "PreferredAuthentications=publickey"]
        windows_write = windows and payload["operation"] == "provider_call"
        timeout = PROFILE_RPC_SECONDS if payload["operation"] in (
            "runtime_profiles", "submit_profile", "result_profile", "cancel_profile") else 15
        if payload["operation"] in ("provider_read", "provider_call"):
            from .mcp_provider_deadlines import ssh_timeout
            timeout = ssh_timeout(payload["operation"], payload.get("provider"), payload.get("tool"))
        if payload['operation'] == 'observer_provision_install':
            timeout = 70
        from .mcp_provider_delivery import (
            MAX_REPLY_BYTES, NodeReplyTooLarge, ProviderSSHExit, gateway_receipt,
            reply_limit, reply_state, reviewed_operation, ssh_hint,
        )
        delivery_started = time.monotonic()
        gateway_receipt(payload, "ssh_start", delivery_started)
        try:
            from .mcp_read_ssh_mux import run_ssh
            from . import mcp_warm_navigation_ssh, mcp_warm_status_ssh
            if deadline is not None:
                if payload["operation"] not in ("runtime_profiles","submit_profile","result_profile","cancel_profile"):
                    raise ValueError("profile deadline on legacy operation")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("profile RPC deadline exhausted")
                timeout = min(timeout, remaining)
            options = {"input": raw, "capture_output": True, "timeout": timeout, "check": True}
            if mcp_warm_status_ssh.applies(self.node, payload):
                completed = mcp_warm_status_ssh.run(self.node, argv, self._run, **options)
            elif mcp_warm_navigation_ssh.applies(self.node, payload):
                completed = mcp_warm_navigation_ssh.run(self.node, argv, self._run, **options)
            else:
                completed = run_ssh(self.node, payload["operation"], argv, self._run, **options)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            if windows_write:
                raise WindowsDeliveryUncertain("outcome_unknown") from None
            if reviewed_operation(payload) is not None:
                if isinstance(exc, subprocess.CalledProcessError):
                    failure = ProviderSSHExit(self.node.node, payload["request_id"],
                                              exc.returncode,
                                              reply_state=reply_state(exc.stdout, self.node.node,
                                                                      payload["request_id"]),
                                              ssh_hint=ssh_hint(exc.stderr))
                    gateway_receipt(payload, "ssh_exit", delivery_started, failure=failure)
                    raise failure from None
                gateway_receipt(payload, "ssh_timeout", delivery_started)
            if payload["operation"] not in ("health_probe_submit", "health_probe_result"):
                raise
            stage = ("ssh_timeout" if isinstance(exc, subprocess.TimeoutExpired)
                     else "ssh_transport" if exc.returncode == 255 else "remote_rejected")
            failure = SSHTransportFailure("probe transport failed")
            failure.stage = stage
            raise failure from None
        except OSError:
            gateway_receipt(payload, "ssh_local_error", delivery_started)
            # Local SSH invocation failed; never classify a remote exit code.
            raise SSHTransportFailure("ssh transport unavailable") from None
        except ValueError:
            gateway_receipt(payload, "ssh_preparation_rejected", delivery_started)
            raise
        try:
            size = len(completed.stdout)
            limit = reply_limit(payload)
            if size > limit:
                raise NodeReplyTooLarge(size, limit)
            if windows:
                from .mcp_provider_delivery import _unique_object
                result = json.loads(completed.stdout, object_pairs_hook=_unique_object)
                if (type(result) is not dict or set(result) != {"node", "request_id", "result"}
                        or type(result["result"]) is not dict):
                    raise ValueError("invalid Windows reply")
                if payload["operation"] in ("provider_read", "provider_call"):
                    observed = result["result"]
                    if (type(observed.get("content")) is not list or not observed["content"]
                            or type(observed.get("isError", False)) is not bool):
                        raise ValueError("missing Windows provider result")
            else:
                result = json.loads(completed.stdout)
            if (type(result) is not dict or result.get("request_id") != payload["request_id"]
                    or result.get("node") != self.node.node):
                raise ValueError("incorrect node response identity")
            if size > MAX_REPLY_BYTES:
                # The larger budget is only for a valid single JPEG, never text.
                from .mcp_gateway_federation import validate_capture_image
                if set(result) != {"node", "request_id", "result"}:
                    raise NodeReplyTooLarge(size, MAX_REPLY_BYTES)
                validate_capture_image(result["result"])
        except (ValueError, TypeError, RecursionError):
            gateway_receipt(payload, "ssh_reply_invalid", delivery_started)
            if windows_write:
                raise WindowsDeliveryUncertain("outcome_unknown") from None
            raise
        gateway_receipt(payload, "ssh_reply_verified", delivery_started)
        return result


class MultiNodeTransport:
    """Select only operator-pinned SSH transports, never RPC-supplied endpoints."""

    def __init__(self, transports):
        if not transports or len(transports) != len(set(transports)):
            raise ValueError("invalid pinned transport inventory")
        self.transports = dict(transports)

    def for_node(self, node):
        try:
            return self.transports[node]
        except (KeyError, TypeError):
            raise PermissionError("node has no pinned execution transport") from None

    def invoke(self, payload, *, deadline=None):
        if type(payload) is not dict:
            raise ValueError("invalid transport payload")
        return self.for_node(payload.get("node")).invoke(payload, **(
            {"deadline":deadline} if deadline is not None else {}))


def pinned_transport(transport, node):
    """Resolve a node using the router, retaining legacy single-node adapters."""
    if isinstance(transport, MultiNodeTransport):
        return transport.for_node(node)
    pinned = transport.node
    if pinned.node != node:
        raise PermissionError("node has no pinned execution transport")
    return transport


class DormantRelay:
    """Explicitly disabled until B2b-3 approves authenticated operations."""

    def __init__(self, ledger: RequestLedger, transport: SSHTransport, *, enabled=False):
        self.ledger = ledger
        self.transport = transport
        self.enabled = enabled

    def _authorized_row(self, request_id):
        if not self.enabled:
            raise PermissionError("remote execution disabled pending B2b-3 authorization")
        row = self.ledger.get(request_id)
        if (row["host_key_sha256"] != pinned_transport(self.transport, row["node"]).node.host_key_sha256):
            raise PermissionError("enrolled node identity changed")
        return row

    def dispatch(self, request_id, *, deadline=None):
        row = self._authorized_row(request_id)
        binding = self.ledger.profile_binding(request_id)
        profile = binding["profile"] if binding else None
        if not self.ledger.claim_dispatch(request_id, profile=profile, **(
                {"deadline":deadline} if binding and deadline is not None else {})):
            current = self.ledger.get(request_id)["state"]
            if binding or current == "failed":
                reason = self.ledger.profile_rejection(request_id)
                if reason is not None:
                    return {"status":current,"reason":reason}
            return current
        payload = {"operation":"submit","node":row["node"],
                   "request_id":request_id,"command":row["command"]}
        if binding:
            payload.update(operation="submit_profile", profile=profile,
                           **profile_wire_fields(binding))
        try:
            if binding and deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("profile dispatch deadline exhausted")
            response = self.transport.invoke(payload, **(
                {"deadline":deadline} if binding and deadline is not None else {}))
            if binding and not self._profile_reply(response, row, binding):
                raise ValueError("unverified runtime profile acknowledgement")
        except SSHTransportFailure:
            self.ledger.mark_dispatched(request_id, confirmed=False)
            return {"status": "uncertain", "failure_stage": "ssh_transport"}
        except (OSError, ValueError, subprocess.SubprocessError):
            self.ledger.mark_dispatched(request_id, confirmed=False)
            return "uncertain"
        if (type(response) is dict and response.get("node") == row["node"]
                and response.get("request_id") == request_id
                and response.get("status") == "rejected"
                and response.get("failure_stage") == "worker_readiness"):
            self.ledger.mark_dispatched(request_id, confirmed=False)
            return {"status": "uncertain", "failure_stage": "worker_readiness"}
        if not binding and type(response) is dict and response == {
                "node": row["node"], "request_id": request_id,
                "status": "rejected", "reason": "capacity_exhausted"}:
            self.ledger.record_profile_rejection(request_id, None)
            return {"status": "failed", "reason": "capacity_exhausted"}
        if (binding and response.get("status") == "rejected"
                and response.get("reason") == "capacity_or_admission"):
            self.ledger.record_profile_rejection(request_id, profile)
            return {"status":"failed", "reason":"capacity_or_admission"}
        if response.get("status") not in {"accepted","queued","running","succeeded"}:
            self.ledger.mark_dispatched(request_id, confirmed=False)
            return "uncertain"
        self.ledger.mark_dispatched(request_id, confirmed=True)
        return "dispatched"

    @staticmethod
    def _profile_reply(data, row, binding):
        return (type(data) is dict and data.get("request_id") == row["request_id"]
                and data.get("node") == row["node"]
                and all(type(data.get(key)) is int and data[key] == value
                        for key, value in profile_wire_fields(binding).items())
                and ("memory_max_bytes" in data) == ("memory_max_bytes" in binding))

    def _rejection_receipt(self, row, binding):
        if not binding and row["state"] != "failed":
            return None
        reason = self.ledger.profile_rejection(row["request_id"])
        if reason is None:
            return None
        return {"node":row["node"], "request_id":row["request_id"],
                "status":"failed", "reason":reason, "result_available":False,
                **(profile_wire_fields(binding) if binding else {})}

    def result(self, request_id, cursor=0):
        row = self._authorized_row(request_id)
        if row["state"] == "reserved":
            if self.ledger.profile_binding(request_id):
                self.ledger.expire_profile_reservation(request_id)
                row = self._authorized_row(request_id)
            if row["state"] == "reserved":
                raise ValueError("request not dispatched")
        if type(cursor) is not int or not 0 <= cursor <= 1048576:
            raise ValueError("invalid cursor")
        binding = self.ledger.profile_binding(request_id)
        rejection = self._rejection_receipt(row, binding)
        if rejection is not None:
            return rejection
        payload = {"operation":"result","node":row["node"],"request_id":request_id,"cursor":cursor}
        if binding:
            payload.update(operation="result_profile", **profile_wire_fields(binding))
        try:
            data = self.transport.invoke(payload)
            if (type(data) is not dict or data.get("node") != row["node"]
                    or data.get("request_id") != request_id
                    or data.get("status") not in (*TERMINAL_STATES, "queued", "running")):
                raise ValueError("unverified result receipt")
            if binding and not self._profile_reply(data, row, binding):
                raise ValueError("unverified runtime profile receipt")
        except (OSError, ValueError, subprocess.SubprocessError):
            # A failed read does not prove the remote command never ran.
            # Never replay submit, erase the ledger, or expose SSH stderr.
            return {"node": row["node"], "request_id": request_id,
                    "status": row["state"], "result_available": False,
                    "reason": "node_result_unavailable"}
        if data["status"] in ("queued", "running"):
            if row["state"] in ("dispatching", "uncertain"):
                state = self.ledger.reconcile_active(
                    request_id, profile=binding["profile"] if binding else None)
            else:
                state = row["state"]
            if state in TERMINAL_STATES:
                return {"node": row["node"], "request_id": request_id,
                        "status": state, "result_available": False,
                        "reason": "node_result_unavailable"}
        if data.get("status") in TERMINAL_STATES:
            self.ledger.record_result_state(request_id, data["status"], **({"profile":binding["profile"]} if binding else {}))
        return data

    def cancel(self, request_id):
        row = self._authorized_row(request_id)
        if row["state"] == "reserved":
            if self.ledger.profile_binding(request_id):
                self.ledger.expire_profile_reservation(request_id)
                row = self._authorized_row(request_id)
            if row["state"] == "reserved":
                raise ValueError("request not dispatched")
        binding = self.ledger.profile_binding(request_id)
        rejection = self._rejection_receipt(row, binding)
        if rejection is not None:
            return rejection
        payload = {"operation":"cancel","node":row["node"],"request_id":request_id}
        if binding:
            payload.update(operation="cancel_profile", **profile_wire_fields(binding))
        data = self.transport.invoke(payload)
        if binding and not self._profile_reply(data, row, binding):
            raise ValueError("unverified runtime profile cancellation")
        return data
