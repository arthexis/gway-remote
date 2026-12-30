"""Durable Watchtower enrollment registry and SQLite transactions.

This module owns schema compatibility, invitation/session semantics, host
attestations, addresses and operation states. Importing it has no side effects.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address, IPv4Network, ip_network
from pathlib import Path
from typing import Iterable

from .bootstrap_script import (
    COLLECTOR_CONTINUATIONS, REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE, SATELLITE_PROFILE,
    SATELLITE_PROFILE_V4, SATELLITE_PROFILE_V5, SATELLITE_PROFILES,
    is_remote_only_device, remote_revision,
)

MANAGED_FRESH_PROFILES = (SATELLITE_PROFILE_V4, SATELLITE_PROFILE_V5, REMOTE_ONLY_PROFILE)
from .bootstrap_profiles import BootstrapProfileUnavailable, catalog_sql, select_profile
from .wireguard_enrollment_contract import DEVICE
from .native_package import PROFILE as WINDOWS_PROFILE


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class EnrollmentRejected(Exception):
    """Public-safe rejection.  Messages must not interpolate request fields."""


class RegistrationLifecycleError(ValueError):
    """Static operator-safe lifecycle diagnostic, never includes request values."""


class FreshDeviceRequired(ValueError):
    """Full-profile issuance requires a clean, authorized enrollment."""


class EnrollmentFailure(Exception):
    """Operator-visible local failure; never returned to the HTTP client."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS invitations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    revoked_at TEXT,
    purpose TEXT NOT NULL DEFAULT 'enroll' CHECK(purpose IN ('enroll','host_identity_repair')),
    replace_authorized INTEGER NOT NULL DEFAULT 0 CHECK(replace_authorized IN (0,1))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_invitation
    ON invitations(device) WHERE consumed_at IS NULL AND revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS bootstrap_sessions (
    id TEXT PRIMARY KEY,
    session_hash TEXT NOT NULL UNIQUE,
    invitation_id TEXT NOT NULL REFERENCES invitations(id),
    device TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    revoked_at TEXT,
    profile TEXT,
    installer_revision TEXT,
    client_sha256 TEXT,
    windows_public_key TEXT,
    runtime_verified_at TEXT,
    runtime_binding TEXT,
    transport_verified_at TEXT
);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL UNIQUE,
    public_key TEXT NOT NULL UNIQUE,
    address TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    operation_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS host_identities (
    device_id INT PRIMARY KEY NOT NULL REFERENCES devices(id),
    device TEXT NOT NULL UNIQUE,
    operation_id TEXT NOT NULL UNIQUE,
    wireguard_identity TEXT NOT NULL,
    host_public_key TEXT NOT NULL,
    enrollment_binding TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','active','revoked')),
    created_at TEXT NOT NULL,
    valid_until TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS host_identity_rotations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    wireguard_identity TEXT NOT NULL,
    previous_host_public_key TEXT NOT NULL,
    next_host_public_key TEXT NOT NULL,
    authorization_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('committed','revoked'))
);
CREATE TABLE IF NOT EXISTS provisioning_resets (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','completed')),
    prior_state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_reset
    ON provisioning_resets(device) WHERE state='pending';
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY,
    device TEXT NOT NULL,
    public_key TEXT NOT NULL,
    address TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('reserved','config_written','runtime_applied','committed','rolled_back','failed')),
    backup_path TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Enrollment:
    operation_id: str
    device: str
    public_key: str
    address: str
    already_active: bool = False


class Ledger:
    """Durable registry. Tokens are hashes; request tokens are never persisted."""

    def __init__(self, path: Path, *, network: str, gateway: str, read_only: bool = False):
        self.path = Path(path)
        self.read_only = read_only
        self.network = ip_network(network, strict=True)
        if not isinstance(self.network, IPv4Network):
            raise ValueError("Watchtower network must be IPv4")
        self.gateway = IPv4Address(gateway)
        if self.gateway not in self.network:
            raise ValueError("gateway must be inside Watchtower network")
        if self.read_only:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("unsafe or missing enrollment ledger")
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("unsafe enrollment ledger")
        with self._connect() as connection:
            device_columns = {row["name"] for row in connection.execute("PRAGMA table_info(devices)")}
            if device_columns and "id" not in device_columns:
                raise EnrollmentFailure("enrollment identity schema requires the reviewed SQL migration")
            connection.executescript(SCHEMA)
            if not device_columns:
                # Fresh database only. Existing ledgers require reviewed SQL 002.
                connection.executescript(catalog_sql())
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(invitations)")}
            if "purpose" not in columns:
                connection.execute(
                    "ALTER TABLE invitations ADD COLUMN purpose TEXT NOT NULL DEFAULT 'enroll'"
                )
            if "replace_authorized" not in columns:
                connection.execute("ALTER TABLE invitations ADD COLUMN replace_authorized INTEGER NOT NULL DEFAULT 0")
            session_columns = {row['name'] for row in connection.execute('PRAGMA table_info(bootstrap_sessions)')}
            # Additive migration; historical profiles retain their exact behavior.
            for column in ("profile", "installer_revision", "client_sha256", "windows_public_key",
                           "runtime_verified_at", "runtime_binding", "transport_verified_at"):
                if column not in session_columns:
                    connection.execute(f"ALTER TABLE bootstrap_sessions ADD COLUMN {column} TEXT")
        self.path.chmod(0o600)

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                                         uri=True, timeout=30, isolation_level=None)
            connection.execute("PRAGMA query_only=ON")
        else:
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _transaction(self):
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    @staticmethod
    def _check_reset(db, device):
        if db.execute("SELECT 1 FROM provisioning_resets WHERE device=? AND state='pending'",
                      (device,)).fetchone():
            raise RegistrationLifecycleError("provisioning reset pending; repeat register reset NODE")

    def _invite_locked(self, db, device, *, minutes=15, purpose="enroll",
                       replace=False, supersede_pending=False, fresh_only=False):
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        if not 1 <= minutes <= 60:
            raise ValueError("invitation lifetime must be between 1 and 60 minutes")
        if purpose not in {"enroll", "host_identity_repair"}:
            raise ValueError("invalid Watchtower invitation purpose")
        self._check_reset(db, device)
        if fresh_only and db.execute("SELECT 1 FROM devices WHERE device=?", (device,)).fetchone():
            raise FreshDeviceRequired("profile bootstrap requires a fresh device; review existing registration")
        token = secrets.token_urlsafe(32)
        ident = secrets.token_hex(16)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        now = _now()
        if supersede_pending:
            db.execute("UPDATE bootstrap_sessions SET revoked_at=? WHERE device=? "
                       "AND consumed_at IS NULL AND revoked_at IS NULL", (now, device))
            db.execute("UPDATE invitations SET revoked_at=? WHERE device=? "
                       "AND consumed_at IS NULL AND revoked_at IS NULL", (now, device))
        db.execute("UPDATE invitations SET revoked_at=? WHERE device=? AND consumed_at IS NULL "
                   "AND revoked_at IS NULL AND expires_at<=?", (now, device, now))
        db.execute("INSERT INTO invitations(id,device,token_hash,expires_at,purpose,replace_authorized) "
                   "VALUES(?,?,?,?,?,?)", (ident, device, _digest(token), expires, purpose, int(replace)))
        return {"id": ident, "device": device, "token": token, "expires_at": expires}

    def invite(self, device: str, *, minutes: int = 15, purpose: str = "enroll",
               replace: bool = False, supersede_pending: bool = False,
               fresh_only: bool = False) -> dict:
        with self._transaction() as db:
            return self._invite_locked(db, device, minutes=minutes, purpose=purpose,
                replace=replace, supersede_pending=supersede_pending, fresh_only=fresh_only)

    def _register_locked(self, db, device, *, minutes, public_url,
                         repair_host_identity=False, replace=False, profile=None, windows_public_key=None):
        if profile in (*SATELLITE_PROFILES, *COLLECTOR_CONTINUATIONS, PRECONNECTED_PROFILE):
            raise BootstrapProfileUnavailable("profile requires its dedicated authorized installation route")
        from urllib.parse import urlsplit
        origin = urlsplit(public_url)
        if (origin.scheme != "https" or origin.hostname != "register.gelectriic.com"
                or origin.username or origin.password or origin.query or origin.fragment
                or origin.path not in ("", "/") or origin.port not in (None, 443)):
            raise ValueError("invalid approved registration origin")
        if repair_host_identity and replace:
            raise ValueError("replacement and host identity repair are mutually exclusive")
        if windows_public_key is not None and profile != WINDOWS_PROFILE:
            raise ValueError("unexpected Windows key")
        installer_revision = client_sha256 = None
        if profile is not None:
            if repair_host_identity or replace:
                raise ValueError("unsupported bootstrap profile or purpose")
            if profile == WINDOWS_PROFILE:
                from .native_package import archive_bytes
                from .wireguard_enrollment_contract import validate_enrollment
                validate_enrollment(dict(device=device, public_key=windows_public_key, token="x"*32))
                if minutes > 15 or not re.fullmatch(r"[a-z][a-z0-9-]{1,14}", device):
                    raise ValueError("invalid Windows bootstrap parameters")
                client_sha256 = hashlib.sha256(archive_bytes()).hexdigest()
            elif profile == REMOTE_ONLY_PROFILE:
                if not is_remote_only_device(device):
                    raise ValueError("unsupported remote-only device")
                installer_revision = remote_revision(profile)
                # Only the canonical standalone client shipped with this trusted
                # runtime may be selected. Never accept an operator/request path.
                client_sha256 = hashlib.sha256(Path(__file__).with_name(
                    "wireguard_satellite.py").read_bytes()).hexdigest()
            elif (profile not in SATELLITE_PROFILES
                    or device not in ("gway-003", "gway-006")
                    or (profile == SATELLITE_PROFILE and device != "gway-003")):
                raise ValueError("unsupported bootstrap profile or purpose")
        invitation = self._invite_locked(db, device, minutes=minutes,
            purpose="host_identity_repair" if repair_host_identity else "enroll",
            replace=replace, supersede_pending=True, fresh_only=bool(profile))
        secret = secrets.token_urlsafe(32)
        session_id = secrets.token_hex(16)
        db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at,profile,"
                   "installer_revision,client_sha256,windows_public_key) VALUES(?,?,?,?,?,?,?,?,?)",
                   (session_id, _digest(secret), invitation["id"], device, invitation["expires_at"],
                    profile, installer_revision, client_sha256, windows_public_key))
        return {"id": session_id, "device": device, "repair_host_identity": repair_host_identity,
                "replace": replace,
                "url": "https://register.gelectriic.com/v1/bootstrap/" + secret + ("?replace=true" if replace else "")
                       + ("#windows=" + client_sha256 if profile == WINDOWS_PROFILE else ""),
                "expires_at": invitation["expires_at"]}

    def register(self, device: str, *, minutes: int = 15, public_url: str,
                 repair_host_identity: bool = False, replace: bool = False,
                 profile: str | None = None, windows_public_key=None) -> dict:
        """Atomically supersede and issue one short-lived bootstrap URL."""
        with self._transaction() as db:
            return self._register_locked(db, device, minutes=minutes, public_url=public_url,
                repair_host_identity=repair_host_identity, replace=replace, profile=profile,
                windows_public_key=windows_public_key)

    def _register_collector_locked(self, db, device: str, *, minutes: int, public_url: str,
                                   profile: str = "ocpp-satellite-collector-v1") -> dict:
        raise BootstrapProfileUnavailable("historical Collector continuation not implemented")

    def _preconnected_identity(self, db, device):
        if not is_remote_only_device(device):
            raise EnrollmentRejected("existing enrollment unavailable")
        try:
            self._check_reset(db, device)
        except ValueError:
            raise EnrollmentRejected("existing enrollment unavailable") from None
        row = db.execute(
            "SELECT d.id,d.public_key,d.operation_id,h.host_public_key,h.enrollment_binding,i.id AS invitation_id "
            "FROM devices d JOIN operations o ON o.id=d.operation_id "
            "JOIN invitations i ON i.token_hash=o.token_hash "
            "JOIN host_identities h ON h.device_id=d.id AND h.device=d.device AND h.wireguard_identity=d.public_key "
            "WHERE d.device=? AND d.state='active' AND o.state='committed' AND i.device=d.device "
            "AND i.consumed_at IS NOT NULL AND i.revoked_at IS NULL AND h.state='active' AND h.valid_until>?", (device, _now())).fetchone()
        if row is None:
            raise EnrollmentRejected("existing attested enrollment unavailable")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_eligibility'").fetchone():
            grant = db.execute("SELECT enabled,host_public_key FROM execution_eligibility WHERE device_id=?", (row["id"],)).fetchone()
            if grant is not None and (grant["enabled"] != 1 or grant["host_public_key"] != row["host_public_key"]):
                raise EnrollmentRejected("existing enrollment held or changed")
        return row

    @staticmethod
    def _install_binding(row):
        return _digest(json.dumps([row["id"], row["operation_id"], row["public_key"], row["host_public_key"],
                                   row["enrollment_binding"], row["invitation_id"]], separators=(",", ":")))

    def _register_preconnected_locked(self, db, device, *, minutes, public_url):
        # Existing committed invitation is a historical foreign-key reference, not reused authorization.
        if not 1 <= minutes <= 60 or public_url.rstrip("/") != "https://register.gelectriic.com":
            raise ValueError("invalid installation session parameters")
        current = self._preconnected_identity(db, device)
        if db.execute("SELECT 1 FROM bootstrap_sessions WHERE device=? AND consumed_at IS NULL "
                      "AND revoked_at IS NULL AND expires_at>?", (device, _now())).fetchone():
            raise RegistrationLifecycleError("another live bootstrap session exists; inspect history")
        secret = secrets.token_urlsafe(32)
        ident = secrets.token_hex(16)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        digest = hashlib.sha256(Path(__file__).with_name("wireguard_satellite.py").read_bytes()).hexdigest()
        db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at,profile,"
                   "installer_revision,client_sha256,install_enrollment_id,install_binding) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (ident, _digest(secret), current["invitation_id"], device, expires, PRECONNECTED_PROFILE,
                    remote_revision(PRECONNECTED_PROFILE), digest, current["id"], self._install_binding(current)))
        return {"id": ident, "device": device, "expires_at": expires,
                "url": "https://register.gelectriic.com/v1/bootstrap/" + secret}

    def _preconnected_session_row(self, db, secret, device, public_key=None):
        current = self._preconnected_identity(db, device)
        row = db.execute("SELECT * FROM bootstrap_sessions WHERE session_hash=? AND device=? AND profile=? "
                         "AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>?",
                         (_digest(secret), device, PRECONNECTED_PROFILE, _now())).fetchone()
        if (row is None or row["install_enrollment_id"] != current["id"] or row["invitation_id"] != current["invitation_id"]
                or row["install_binding"] != self._install_binding(current)
                or (public_key is not None and current["public_key"] != public_key)
                or row["installer_revision"] != remote_revision(PRECONNECTED_PROFILE)
                or not isinstance(row["client_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["client_sha256"])):
            raise EnrollmentRejected("existing installation session rejected")
        return row, current

    def preconnected_session_identity(self, secret, device, public_key):
        with self._connect() as db:
            _, current = self._preconnected_session_row(db, secret, device, public_key)
            return current["host_public_key"]

    def complete_preconnected_install(self, secret, device, public_key, verified_host_key):
        """Consume verified install proof only; no transport, invitation or eligibility mutations."""
        with self._transaction() as db:
            row, current = self._preconnected_session_row(db, secret, device, public_key)
            if current["host_public_key"] != verified_host_key:
                raise EnrollmentRejected("existing installation identity changed")
            now = _now()
            db.execute("UPDATE bootstrap_sessions SET consumed_at=?,runtime_verified_at=? WHERE id=?",
                       (now, now, row["id"]))
            return True

    def register_catalog(self, device: str, *, profile: str, implementation: str,
                         minutes: int, public_url: str, windows_public_key=None) -> dict:
        """Select the reviewed catalog entry before any issuance side effects."""
        with self._transaction() as db:
            recipe = select_profile(db, profile, implementation)
            if recipe == PRECONNECTED_PROFILE:
                if windows_public_key is not None:
                    raise ValueError("unexpected Windows key")
                result = self._register_preconnected_locked(db, device, minutes=minutes, public_url=public_url)
            else:
                result = self._register_locked(db, device, minutes=minutes, public_url=public_url,
                                               profile=recipe, windows_public_key=windows_public_key)
            db.execute("UPDATE bootstrap_sessions SET selected_profile=?, implementation=? WHERE id=?",
                       (profile, implementation, result["id"]))
            return result

    def register_collector_continuation(self, device: str, *, minutes: int, public_url: str,
                                        profile: str = "ocpp-satellite-collector-v1") -> dict:
        with self._transaction() as db:
            return self._register_collector_locked(db, device, minutes=minutes,
                                                    public_url=public_url, profile=profile)

    def renew_bootstrap(self, device, *, minutes, public_url):
        """Reissue only the latest unconsumed, unrevoked authorization and its exact profile."""
        if not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        with self._transaction() as db:
            self._check_reset(db, device)
            row = db.execute(
                "SELECT s.*,i.purpose,i.replace_authorized,i.revoked_at AS invitation_revoked,"
                "i.consumed_at AS invitation_consumed FROM bootstrap_sessions s "
                "JOIN invitations i ON i.id=s.invitation_id WHERE s.device=? "
                "AND s.consumed_at IS NULL AND s.revoked_at IS NULL AND i.revoked_at IS NULL "
                "ORDER BY s.expires_at DESC,s.id DESC LIMIT 1", (device,)).fetchone()
            if (row is None or row["consumed_at"] or row["revoked_at"] or row["invitation_revoked"]
                    or row["purpose"] != "enroll" or row["replace_authorized"]):
                raise RegistrationLifecycleError("no renewable bootstrap; inspect history and explicitly register the node")
            profile = row["profile"]
            if profile == WINDOWS_PROFILE:
                raise RegistrationLifecycleError("explicitly reissue Windows registration with the approved key")
            if profile == PRECONNECTED_PROFILE:
                raise RegistrationLifecycleError("explicitly reissue existing-connectivity installation after checking history")
            if profile in (*SATELLITE_PROFILES, *COLLECTOR_CONTINUATIONS):
                raise BootstrapProfileUnavailable("historical OCPP bootstrap profile not implemented")
            if row["invitation_consumed"]:
                raise RegistrationLifecycleError("enrollment already committed; use authorized Collector continuation or inspect status")
            if profile == REMOTE_ONLY_PROFILE:
                current_digest = hashlib.sha256(Path(__file__).with_name(
                    "wireguard_satellite.py").read_bytes()).hexdigest()
                if (row["installer_revision"] != remote_revision(profile)
                        or row["client_sha256"] != current_digest):
                    raise RegistrationLifecycleError("remote-only recipe changed; explicitly register a new session")
            selected = row["selected_profile"] if "selected_profile" in row.keys() else None
            implementation = row["implementation"] if "implementation" in row.keys() else None
            if selected is not None and select_profile(db, selected, implementation) != profile:
                raise BootstrapProfileUnavailable("bootstrap recipe changed; explicit registration required")
            result = self._register_locked(db, device, minutes=minutes, public_url=public_url, profile=profile)
            if selected is not None:
                db.execute("UPDATE bootstrap_sessions SET selected_profile=?, implementation=? WHERE id=?",
                           (selected, implementation, result["id"]))
            return result

    @staticmethod
    def _revoke_node_locked(db, device, *, reset=False):
        now = _now()
        if reset:
            # A reset explicitly ends all outstanding enrollment authorizations.
            db.execute("UPDATE invitations SET revoked_at=? WHERE device=? "
                       "AND consumed_at IS NULL AND revoked_at IS NULL", (now, device))
        else:
            # URL revocation is narrower: an independent invitation may authorize
            # host rotation, and must not be cancelled by an unrelated URL revoke.
            db.execute("UPDATE invitations SET revoked_at=? WHERE device=? "
                       "AND consumed_at IS NULL AND revoked_at IS NULL AND id IN "
                       "(SELECT invitation_id FROM bootstrap_sessions WHERE device=? "
                       "AND consumed_at IS NULL AND revoked_at IS NULL)", (now, device, device))
        return db.execute("UPDATE bootstrap_sessions SET revoked_at=? WHERE device=? "
                          "AND consumed_at IS NULL AND revoked_at IS NULL", (now, device)).rowcount

    def revoke_node_bootstraps(self, device):
        if not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        with self._transaction() as db:
            return self._revoke_node_locked(db, device)

    def _reset_plan_locked(self, db, device):
        if not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        pending = db.execute("SELECT * FROM provisioning_resets WHERE device=? AND state='pending'",
                             (device,)).fetchone()
        if pending:
            return pending["id"], json.loads(pending["prior_state"])
        def get(table):
            row = db.execute("SELECT * FROM " + table + " WHERE device=?", (device,)).fetchone()
            return dict(row) if row else None
        peer, host = get("devices"), get("host_identities")
        grant = get("execution_eligibility") if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_eligibility'").fetchone() else None
        if (peer and peer["state"] != "active") or (host and host["state"] != "active"):
            raise RegistrationLifecycleError("pending or revoked identity requires separate operator review")
        if grant and not grant["enabled"]:
            raise RegistrationLifecycleError("explicit execution hold; reset cannot clear it")
        if db.execute("SELECT 1 FROM operations WHERE device=? AND state NOT IN ('committed','rolled_back')",
                      (device,)).fetchone():
            raise RegistrationLifecycleError("incomplete enrollment operation; reconcile before reset")
        if not peer and (host or grant):
            raise RegistrationLifecycleError("orphaned security authority; operator review required")
        return None, {"peer": peer, "host": host, "grant": grant}

    def reset_plan(self, device):
        with self._connect() as db:
            db.execute("BEGIN")
            return self._reset_plan_locked(db, device)

    def reset_unenrolled(self, device):
        """Revoke all outstanding authorization when no managed identity exists."""
        with self._transaction() as db:
            ident, prior = self._reset_plan_locked(db, device)
            if ident or prior["peer"] is not None:
                raise RegistrationLifecycleError("reset authority changed; inspect and retry")
            return self._revoke_node_locked(db, device, reset=True)

    def begin_reset(self, device, expected):
        with self._transaction() as db:
            ident, prior = self._reset_plan_locked(db, device)
            if prior != expected:
                raise RegistrationLifecycleError("reset authority changed; inspect and retry")
            if ident:
                return ident
            ident = secrets.token_hex(16)
            self._revoke_node_locked(db, device, reset=True)
            db.execute("INSERT INTO provisioning_resets(id,device,state,prior_state,created_at) "
                       "VALUES(?,?,'pending',?,?)", (ident, device, json.dumps(prior), _now()))
            # Remove the node from newly generated inventory before touching its peer.
            db.execute("UPDATE devices SET state='revoked' WHERE device=?", (device,))
            return ident

    def finish_reset(self, device, ident):
        with self._transaction() as db:
            pending = db.execute("SELECT prior_state FROM provisioning_resets WHERE id=? AND device=? "
                                 "AND state='pending'", (ident, device)).fetchone()
            if not pending:
                raise RegistrationLifecycleError("reset journal unavailable")
            prior = json.loads(pending["prior_state"])
            if prior["peer"] is not None:
                current = db.execute("SELECT * FROM devices WHERE device=?", (device,)).fetchone()
                if not current or dict(current) != {**prior["peer"], "state": "revoked"}:
                    raise RegistrationLifecycleError("reset identity changed; operator review required")
            host = db.execute("SELECT * FROM host_identities WHERE device=?", (device,)).fetchone()
            if (dict(host) if host else None) != prior["host"]:
                raise RegistrationLifecycleError("reset host authority changed; operator review required")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_eligibility'").fetchone():
                grant = db.execute("SELECT * FROM execution_eligibility WHERE device=?", (device,)).fetchone()
                if (dict(grant) if grant else None) != prior["grant"]:
                    raise RegistrationLifecycleError("reset execution authority changed; operator review required")
            # Preserve every former authority in the journal and every operation/invitation receipt.
            if prior["grant"] is not None:
                db.execute("DELETE FROM execution_eligibility WHERE device=?", (device,))
            db.execute("DELETE FROM host_identities WHERE device=?", (device,))
            db.execute("DELETE FROM devices WHERE device=? AND state='revoked'", (device,))
            db.execute("UPDATE provisioning_resets SET state='completed',completed_at=? WHERE id=?",
                       (_now(), ident))

    def _remote_only_session_row(self, db, secret, device, public_key):
        """Resolve only a live, issuance-bound, committed and attested peer."""
        if not is_remote_only_device(device):
            raise EnrollmentRejected("remote-only completion rejected")
        row = db.execute(
            "SELECT s.*,h.host_public_key FROM bootstrap_sessions s "
            "JOIN invitations i ON i.id=s.invitation_id "
            "JOIN devices d ON d.device=s.device "
            "JOIN operations o ON o.id=d.operation_id AND o.token_hash=i.token_hash "
            "JOIN host_identities h ON h.device_id=d.id AND h.device=d.device AND h.wireguard_identity=d.public_key "
            "WHERE s.session_hash=? AND s.device=? AND d.public_key=? AND s.profile=? "
            "AND s.consumed_at IS NULL AND s.revoked_at IS NULL AND s.expires_at>? "
            "AND i.device=s.device AND i.purpose='enroll' AND i.replace_authorized=0 "
            "AND i.consumed_at IS NOT NULL AND i.revoked_at IS NULL "
            "AND d.state='active' AND o.state='committed' AND h.state='active' AND h.valid_until>?",
            (_digest(secret), device, public_key, REMOTE_ONLY_PROFILE, _now(), _now())).fetchone()
        if (row is None or row["installer_revision"] != remote_revision(REMOTE_ONLY_PROFILE)
                or not isinstance(row["client_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["client_sha256"])):
            raise EnrollmentRejected("remote-only completion rejected")
        return row

    def remote_only_session_identity(self, secret: str, device: str, public_key: str) -> str:
        with self._connect() as db:
            return self._remote_only_session_row(db, secret, device, public_key)["host_public_key"]

    def record_remote_only_runtime(self, secret, device, public_key, host_key):
        """Record a verified local-runtime proof, not transport or eligibility."""
        with self._transaction() as db:
            row = self._remote_only_session_row(db, secret, device, public_key)
            if row["host_public_key"] != host_key:
                raise EnrollmentRejected("remote-only completion rejected")
            binding = _digest(public_key + "\n" + host_key)
            if row["runtime_binding"] not in (None, binding):
                raise EnrollmentRejected("remote-only completion identity changed")
            db.execute("UPDATE bootstrap_sessions SET runtime_verified_at=COALESCE(runtime_verified_at,?),"
                       "runtime_binding=? WHERE id=?", (_now(), binding, row["id"]))

    def collector_session_identity(self, secret: str, device: str, public_key: str) -> str:
        """Return the attested public host key only for a live, bound session."""
        with self._connect() as db:
            row = db.execute(
                "SELECT h.host_public_key FROM bootstrap_sessions s "
                "JOIN invitations i ON i.id=s.invitation_id "
                "JOIN devices d ON d.device=s.device "
                "JOIN operations o ON o.id=d.operation_id AND o.token_hash=i.token_hash "
                "JOIN host_identities h ON h.device_id=d.id AND h.device=d.device AND h.wireguard_identity=d.public_key "
                "WHERE s.session_hash=? AND s.device=? AND d.public_key=? "
                "AND s.profile IN ('ocpp-satellite-v2','ocpp-satellite-v3','ocpp-satellite-v4','ocpp-satellite-v5','ocpp-satellite-collector-v1','ocpp-satellite-collector-v2') "
                "AND s.consumed_at IS NULL AND s.revoked_at IS NULL AND s.expires_at>? "
                "AND i.consumed_at IS NOT NULL AND i.revoked_at IS NULL "
                "AND d.state='active' AND o.state='committed' AND h.state='active' AND h.valid_until>?",
                (_digest(secret), device, public_key, _now(), _now())).fetchone()
        if row is None or device not in ("gway-003", "gway-006"):
            raise EnrollmentRejected("Collector provisioning rejected")
        return row["host_public_key"]

    def bootstrap_session(self, secret: str) -> dict:
        """Inspect a URL bearer without exposing an invitation or changing state."""
        if not isinstance(secret, str) or len(secret) > 128 or len(secret) < 32:
            raise EnrollmentRejected("bootstrap rejected")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT s.*, i.revoked_at AS invitation_revoked, i.consumed_at AS invitation_consumed, i.purpose, i.replace_authorized "
                "FROM bootstrap_sessions s JOIN invitations i ON i.id=s.invitation_id "
                "WHERE s.session_hash=?", (_digest(secret),),
            ).fetchone()
        if (row is None or row["revoked_at"] or row["consumed_at"] or
                row["invitation_revoked"] or
                row["expires_at"] <= _now()):
            raise EnrollmentRejected("bootstrap rejected")
        result = {"id": row["id"], "device": row["device"], "expires_at": row["expires_at"],
                  "repair_host_identity": row["purpose"] == "host_identity_repair",
                  "replace": bool(row["replace_authorized"]),
                  **({"profile": row["profile"]} if "profile" in row.keys() and row["profile"] else {})}
        if result.get("profile") == WINDOWS_PROFILE:
            result.update(client_sha256=row["client_sha256"], windows_public_key=row["windows_public_key"])
        if result.get("profile") == PRECONNECTED_PROFILE:
            with self._connect() as db:
                bound, current = self._preconnected_session_row(db, secret, row["device"])
                result.update(installer_revision=bound["installer_revision"], client_sha256=bound["client_sha256"],
                              existing_public_key=current["public_key"])
        if result.get("profile") == REMOTE_ONLY_PROFILE:
            if (row["installer_revision"] != remote_revision(REMOTE_ONLY_PROFILE)
                    or not isinstance(row["client_sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", row["client_sha256"])):
                raise EnrollmentRejected("remote-only recipe unavailable")
            result.update(installer_revision=row["installer_revision"], client_sha256=row["client_sha256"])
        return result

    def complete_bootstrap(self, secret: str, device: str, public_key: str, *,
                           profile: str | None = None, managed_host_key: str | None = None) -> bool:
        """Consume URL after client confirms local installation and startup."""
        if profile == PRECONNECTED_PROFILE:
            raise EnrollmentRejected("existing installation requires its dedicated verified completion")
        from .bootstrap_script import MANAGED_SATELLITE_PROFILES
        managed = profile in (*MANAGED_SATELLITE_PROFILES, REMOTE_ONLY_PROFILE)
        if profile == REMOTE_ONLY_PROFILE and (managed_host_key is None or not is_remote_only_device(device)):
            raise EnrollmentRejected("remote-only completion rejected")
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM bootstrap_sessions WHERE session_hash=?", (_digest(secret),),
            ).fetchone()
            if (row is None or row["device"] != device or row["revoked_at"]
                    or row["profile"] != profile):
                raise EnrollmentRejected("bootstrap rejected")
            peer = connection.execute(
                "SELECT 1 FROM devices WHERE device=? AND public_key=? AND state='active'",
                (device, public_key),
            ).fetchone()
            if peer is None:
                raise EnrollmentRejected("bootstrap rejected")
            if profile is not None:
                binding = connection.execute(
                    "SELECT 1 FROM devices d JOIN operations o ON o.id=d.operation_id "
                    "JOIN invitations i ON i.token_hash=o.token_hash "
                    "WHERE d.device=? AND i.id=? AND o.state='committed' "
                    "AND i.consumed_at IS NOT NULL AND i.revoked_at IS NULL",
                    (device, row["invitation_id"]),
                ).fetchone()
                if binding is None:
                    raise EnrollmentRejected("bootstrap rejected")
            if profile == REMOTE_ONLY_PROFILE:
                bound = self._remote_only_session_row(connection, secret, device, public_key)
                if (bound["host_public_key"] != managed_host_key or not bound["runtime_verified_at"]
                        or bound["runtime_binding"] != _digest(public_key + "\n" + managed_host_key)):
                    raise EnrollmentRejected("remote-only runtime proof required")
            if row["consumed_at"]:
                return False
            if managed and row["expires_at"] <= _now():
                raise EnrollmentRejected("bootstrap rejected")
            if managed:
                # Completion is a privileged issuance-bound management admission,
                # not a general-purpose grant. Commit with the session atomically.
                from .watchtower_exec_eligibility import DDL
                identity = connection.execute(
                    "SELECT host_public_key FROM host_identities WHERE device=? AND wireguard_identity=? "
                    "AND state='active' AND valid_until>?", (device, public_key, _now())).fetchone()
                if (managed_host_key is None or identity is None
                        or identity["host_public_key"] != managed_host_key):
                    raise EnrollmentRejected("managed bootstrap identity unavailable")
                connection.execute(DDL)
                grant = connection.execute("SELECT enabled,host_public_key FROM execution_eligibility WHERE device=?",
                                           (device,)).fetchone()
                # An emergency revoke is a hold; an outstanding URL cannot clear it.
                if grant is not None and (grant["enabled"] != 1 or grant["host_public_key"] != managed_host_key):
                    raise EnrollmentRejected("managed bootstrap held or identity changed")
                if grant is None:
                    connection.execute(
                        "INSERT INTO execution_eligibility(device_id,device,host_public_key,enabled,updated_at,updated_by) VALUES((SELECT id FROM devices WHERE device=?),?,?,1,?,?)",
                        (device, device, managed_host_key, _now(), "managed-bootstrap"))
            completed_at = _now()
            if profile == REMOTE_ONLY_PROFILE:
                connection.execute("UPDATE bootstrap_sessions SET transport_verified_at=? WHERE id=?",
                                   (completed_at, row["id"]))
            connection.execute(
                "UPDATE bootstrap_sessions SET consumed_at=? WHERE id=?", (completed_at, row["id"]),
            )
            return True

    def revoke_bootstrap(self, session_id: str) -> bool:
        """Revoke bootstrap and matching unused invitation together."""
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT invitation_id FROM bootstrap_sessions WHERE id=? AND revoked_at IS NULL "
                "AND consumed_at IS NULL", (session_id,),
            ).fetchone()
            if row is None:
                return False
            now = _now()
            connection.execute("UPDATE bootstrap_sessions SET revoked_at=? WHERE id=?", (now, session_id))
            connection.execute("UPDATE invitations SET revoked_at=? WHERE id=? AND consumed_at IS NULL",
                               (now, row["invitation_id"]))
        return True

    def bootstrap_status(self, device: str | None = None, *, all_rows: bool = False) -> list[dict]:
        """Metadata only; the legacy no-argument JSON contract is unchanged."""
        if device is not None and not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        sql = "SELECT * FROM bootstrap_sessions"
        params = ()
        if device is not None:
            sql += " WHERE device=?"
            params = (device,)
        sql += " ORDER BY expires_at DESC, id DESC"
        if not all_rows:
            sql += " LIMIT 100"
        with self._connect() as connection:
            rows = connection.execute(sql, params)
            result = []
            for row in rows:
                receipt = {k: row[k] for k in ("id", "device", "expires_at", "consumed_at", "revoked_at")}
                if row["profile"] is not None:
                    receipt["profile"] = row["profile"]
                if "selected_profile" in row.keys() and row["selected_profile"] is not None:
                    receipt.update(selected_profile=row["selected_profile"], implementation=row["implementation"])
                if row["profile"] == REMOTE_ONLY_PROFILE:
                    enrolled = connection.execute(
                        "SELECT o.updated_at FROM operations o JOIN invitations i ON o.token_hash=i.token_hash "
                        "WHERE i.id=? AND o.device=? AND o.state='committed'",
                        (row["invitation_id"], row["device"])).fetchone()
                    receipt.update(installer_revision=row["installer_revision"], client_sha256=row["client_sha256"],
                                   wireguard_enrolled_at=enrolled[0] if enrolled else None,
                                   runtime_configured_at=row["runtime_verified_at"],
                                   transport_verified_at=row["transport_verified_at"],
                                   eligibility_admitted_at=row["consumed_at"],
                                   execution_terminal="unverified")
                result.append(receipt)
            return result

    def registration_status(self, device: str | None = None) -> list[dict]:
        """Consistent, secret-free enrollment and bootstrap overview.

        Ledger state is not a live network or execution-eligibility probe.
        """
        if device is not None and not DEVICE.fullmatch(device):
            raise ValueError("invalid Watchtower device")
        with self._connect() as connection:
            connection.execute("BEGIN")
            nodes = ([device] if device is not None else [
                row[0] for row in connection.execute(
                    "SELECT device FROM devices UNION SELECT device FROM bootstrap_sessions UNION SELECT device FROM provisioning_resets ORDER BY device"
                )
            ])
            now = _now()
            result = []
            has_grants = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_eligibility'"
            ).fetchone() is not None
            for node in nodes:
                enrollment = connection.execute(
                    "SELECT state FROM devices WHERE device=?", (node,)
                ).fetchone()
                host = connection.execute(
                    "SELECT state,valid_until FROM host_identities WHERE device=?", (node,)
                ).fetchone()
                sessions = connection.execute(
                    "SELECT s.expires_at,s.profile,s.consumed_at,s.revoked_at,"
                    "i.revoked_at AS invitation_revoked,i.consumed_at AS invitation_consumed,"
                    "i.expires_at AS invitation_expires "
                    "FROM bootstrap_sessions s JOIN invitations i ON i.id=s.invitation_id "
                    "WHERE s.device=? ORDER BY s.expires_at DESC,s.id DESC", (node,)
                ).fetchall()
                def state(row):
                    if row["consumed_at"]:
                        return "consumed"
                    if row["revoked_at"] or row["invitation_revoked"]:
                        return "revoked"
                    if row["expires_at"] <= now or (
                        not row["invitation_consumed"] and row["invitation_expires"] <= now
                    ):
                        return "expired"
                    return "available"
                current = next((row for row in sessions if state(row) == "available"),
                               sessions[0] if sessions else None)
                host_state = host["state"] if host else "absent"
                if host_state == "active" and host["valid_until"] <= now:
                    host_state = "expired"
                reset = connection.execute("SELECT state FROM provisioning_resets WHERE device=? ORDER BY created_at DESC,id DESC LIMIT 1", (node,)).fetchone()
                eligible = "unknown"
                if enrollment and enrollment["state"] == "active":
                    eligible = "not eligible"
                    if host_state == "active" and has_grants:
                        match = connection.execute("SELECT 1 FROM execution_eligibility e JOIN host_identities h ON h.device_id=e.device_id AND h.device=e.device JOIN devices d ON d.id=e.device_id AND d.device=e.device WHERE e.device=? AND e.enabled=1 AND e.host_public_key=h.host_public_key AND h.wireguard_identity=d.public_key", (node,)).fetchone()
                        if match:
                            eligible = "eligible"
                hold = has_grants and connection.execute(
                    "SELECT 1 FROM execution_eligibility WHERE device=? AND enabled=0", (node,)
                ).fetchone() is not None
                unresolved = connection.execute(
                    "SELECT 1 FROM operations WHERE device=? AND state NOT IN ('committed','rolled_back') LIMIT 1",
                    (node,),
                ).fetchone() is not None
                result.append({
                    "execution_hold": hold,
                    "operation_unresolved": unresolved,
                    "bootstrap_incomplete": bool(current and current["invitation_consumed"]
                                                 and not current["consumed_at"]
                                                 and state(current) != "revoked"),
                    "reset": reset["state"] if reset else "absent",
                    "device": node,
                    "enrollment": enrollment["state"] if enrollment else "absent",
                    "host_attestation": host_state,
                    "reachability": "unknown",
                    "execution_eligibility": eligible,
                    "bootstrap": state(current) if current else "absent",
                    "profile": current["profile"] if current else None,
                    "expires_at": current["expires_at"] if current else None,
                    "historical_count": max(0, len(sessions) - 1),
                })
            connection.execute("COMMIT")
        return result

    def revoke(self, invitation_id: str) -> bool:
        with self._transaction() as connection:
            result = connection.execute("UPDATE invitations SET revoked_at=? WHERE id=? AND consumed_at IS NULL AND revoked_at IS NULL", (_now(), invitation_id))
        return result.rowcount == 1

    def _allocate(self, connection: sqlite3.Connection, occupied: Iterable[str]) -> str:
        reserved = {self.gateway}
        for value in occupied:
            try:
                item = ip_network(value, strict=False)
            except ValueError:
                continue
            if item.version == 4:
                reserved.update(item.hosts() if item.prefixlen < 32 else [item.network_address])
        reserved.update(IPv4Address(row[0].split("/", 1)[0]) for row in connection.execute("SELECT address FROM devices"))
        for candidate in self.network.hosts():
            if candidate not in reserved:
                return f"{candidate}/32"
        raise EnrollmentFailure("Watchtower address pool is exhausted")

    def reserve(self, *, device: str, public_key: str, token: str, occupied: Iterable[str], backup_directory: Path | None = None, ssh_host_key: str | None = None) -> Enrollment:
        from .host_identity import validate_public_key
        if ssh_host_key is not None:
            ssh_host_key = validate_public_key(ssh_host_key)
        now = _now()
        token_hash = _digest(token)
        with self._transaction() as connection:
            try:
                self._check_reset(connection, device)
            except ValueError:
                raise EnrollmentRejected("enrollment rejected") from None
            invitation = connection.execute("SELECT * FROM invitations WHERE token_hash=?", (token_hash,)).fetchone()
            windows = False
            managed_fresh = False
            if invitation is None:
                session = connection.execute(
                    "SELECT * FROM bootstrap_sessions WHERE session_hash=?", (token_hash,),
                ).fetchone()
                if (session is None or session["device"] != device or session["revoked_at"]
                        or session["consumed_at"] or session["expires_at"] <= now
                        or session["profile"] in (*COLLECTOR_CONTINUATIONS, PRECONNECTED_PROFILE)):
                    raise EnrollmentRejected("enrollment rejected")
                invitation = connection.execute(
                    "SELECT * FROM invitations WHERE id=?", (session["invitation_id"],),
                ).fetchone()
                windows = session["profile"] == WINDOWS_PROFILE
                if windows and (session["windows_public_key"] != public_key or ssh_host_key is not None
                                or invitation["consumed_at"]):
                    raise EnrollmentRejected("enrollment rejected")
                token_hash = invitation["token_hash"]
                managed_fresh = session["profile"] in MANAGED_FRESH_PROFILES
            if invitation is None or invitation["revoked_at"]:
                raise EnrollmentRejected("enrollment rejected")
            if invitation["device"] != device:
                raise EnrollmentRejected("enrollment rejected")
            if invitation["purpose"] != "enroll":
                raise EnrollmentRejected("enrollment rejected")
            if managed_fresh or windows:
                if managed_fresh and ssh_host_key is None:
                    raise EnrollmentRejected("enrollment rejected")
                reset = connection.execute(
                    "SELECT prior_state FROM provisioning_resets WHERE device=? AND state='completed' "
                    "ORDER BY completed_at DESC, id DESC LIMIT 1", (device,)).fetchone()
                if reset:
                    prior = json.loads(reset["prior_state"])
                    if (prior["peer"] and prior["peer"]["public_key"] != public_key
                            or prior["host"] and prior["host"]["host_public_key"] != ssh_host_key):
                        raise EnrollmentRejected("enrollment rejected")
            existing = connection.execute("SELECT * FROM devices WHERE device=?", (device,)).fetchone()
            if existing is not None:
                if existing["public_key"] != public_key or existing["state"] == "revoked":
                    raise EnrollmentRejected("enrollment rejected")
                identity = connection.execute("SELECT host_public_key FROM host_identities WHERE device=?", (device,)).fetchone()
                if ssh_host_key is not None and (identity is None or identity["host_public_key"] != ssh_host_key):
                    raise EnrollmentRejected("enrollment rejected")
                operation = connection.execute("SELECT * FROM operations WHERE id=?", (existing["operation_id"],)).fetchone()
                if (managed_fresh or windows) and (not operation or operation["token_hash"] != token_hash):
                    raise EnrollmentRejected("enrollment rejected")
                if operation and operation["state"] == "committed":
                    return Enrollment(operation["id"], device, public_key, existing["address"], True)
                return Enrollment(existing["operation_id"], device, public_key, existing["address"])
            if invitation["consumed_at"] or invitation["expires_at"] <= now:
                raise EnrollmentRejected("enrollment rejected")
            duplicate = connection.execute("SELECT 1 FROM devices WHERE public_key=?", (public_key,)).fetchone()
            if duplicate:
                raise EnrollmentRejected("enrollment rejected")
            address = self._allocate(connection, occupied)
            operation_id = secrets.token_hex(16)
            backup_path = str(Path(backup_directory) / f"{operation_id}.conf") if backup_directory else None
            connection.execute("INSERT INTO devices(device,public_key,address,state,operation_id) VALUES(?,?,?,?,?)", (device, public_key, address, "pending", operation_id))
            connection.execute("INSERT INTO operations(id,device,public_key,address,token_hash,state,backup_path,created_at,updated_at) VALUES(?,?,?,?,?,'reserved',?,?,?)", (operation_id, device, public_key, address, token_hash, backup_path, now, now))
            if ssh_host_key is not None:
                connection.execute(
                    "INSERT INTO host_identities(device_id,device,operation_id,wireguard_identity,host_public_key,enrollment_binding,state,created_at,valid_until) VALUES((SELECT id FROM devices WHERE device=?),?,?,?,?,?,'pending',?,?)",
                    (device, device, operation_id, public_key, ssh_host_key,
                     hashlib.sha256(invitation["id"].encode("ascii")).hexdigest(), now,
                     (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()))
        return Enrollment(operation_id, device, public_key, address)

    def repair_host_identity(self, *, device: str, public_key: str, token: str,
                             ssh_host_key: str) -> Enrollment:
        """Attach the first attestation to an unchanged active tunnel.

        This is intentionally narrower than enrollment: a purpose-bound,
        one-time repair invitation may only bind the active device's existing
        WireGuard identity to its current ED25519 host public key.  It never
        allocates an address or invokes WireGuard.
        """
        from .host_identity import validate_public_key

        host_key = validate_public_key(ssh_host_key)
        now = _now()
        token_hash = _digest(token)
        with self._transaction() as connection:
            invitation = connection.execute(
                "SELECT * FROM invitations WHERE token_hash=?", (token_hash,)
            ).fetchone()
            if invitation is None:
                session = connection.execute(
                    "SELECT * FROM bootstrap_sessions WHERE session_hash=?", (token_hash,)
                ).fetchone()
                if (session is None or session["device"] != device or session["revoked_at"]
                        or session["consumed_at"] or session["expires_at"] <= now):
                    raise EnrollmentRejected("host identity repair rejected")
                invitation = connection.execute(
                    "SELECT * FROM invitations WHERE id=?", (session["invitation_id"],)
                ).fetchone()
                token_hash = invitation["token_hash"] if invitation else token_hash
            if (invitation is None or invitation["device"] != device or invitation["revoked_at"]
                    or invitation["purpose"] != "host_identity_repair"):
                raise EnrollmentRejected("host identity repair rejected")
            peer = connection.execute(
                "SELECT * FROM devices WHERE device=? AND state='active'", (device,)
            ).fetchone()
            if peer is None or peer["public_key"] != public_key:
                raise EnrollmentRejected("host identity repair rejected")
            identity = connection.execute(
                "SELECT * FROM host_identities WHERE device=?", (device,)
            ).fetchone()
            if identity is not None:
                if (identity["state"] != "active"
                        or identity["wireguard_identity"] != public_key
                        or identity["host_public_key"] != host_key):
                    raise EnrollmentRejected("host identity repair rejected")
                return Enrollment(peer["operation_id"], device, public_key, peer["address"], True)
            if invitation["consumed_at"] or invitation["expires_at"] <= now:
                raise EnrollmentRejected("host identity repair rejected")
            operation_id = secrets.token_hex(16)
            binding = hashlib.sha256(invitation["id"].encode("ascii")).hexdigest()
            connection.execute(
                "INSERT INTO operations(id,device,public_key,address,token_hash,state,detail,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'committed','host_identity_repair',?,?)",
                (operation_id, device, public_key, peer["address"], token_hash, now, now),
            )
            connection.execute(
                "INSERT INTO host_identities(device_id,device,operation_id,wireguard_identity,host_public_key,enrollment_binding,state,created_at,valid_until) "
                "VALUES((SELECT id FROM devices WHERE device=?),?,?,?,?,?,'active',?,?)",
                (device, device, operation_id, public_key, host_key, binding, now,
                 (datetime.now(timezone.utc) + timedelta(days=365)).isoformat()),
            )
            connection.execute("UPDATE invitations SET consumed_at=? WHERE id=?", (now, invitation["id"]))
        return Enrollment(operation_id, device, public_key, peer["address"], True)

    def advance(self, operation_id: str, state: str, *, backup_path: str | None = None, detail: str = "") -> None:
        allowed = {"config_written", "runtime_applied", "committed", "rolled_back", "failed"}
        if state not in allowed:
            raise ValueError("invalid operation state")
        with self._transaction() as connection:
            result = connection.execute("UPDATE operations SET state=?, backup_path=COALESCE(?, backup_path), detail=?, updated_at=? WHERE id=?", (state, backup_path, detail, _now(), operation_id))
            if result.rowcount != 1:
                raise EnrollmentFailure("unknown Watchtower operation")
            if state == "committed":
                operation = connection.execute("SELECT token_hash FROM operations WHERE id=?", (operation_id,)).fetchone()
                connection.execute("UPDATE devices SET state='active' WHERE operation_id=?", (operation_id,))
                connection.execute("UPDATE host_identities SET state='active' WHERE operation_id=?", (operation_id,))
                connection.execute("UPDATE invitations SET consumed_at=? WHERE token_hash=?", (_now(), operation["token_hash"]))
                connection.execute(
                    "UPDATE bootstrap_sessions SET consumed_at=? WHERE profile=? AND invitation_id IN "
                    "(SELECT id FROM invitations WHERE token_hash=?)",
                    (_now(), WINDOWS_PROFILE, operation["token_hash"]))
            elif state in {"rolled_back", "failed"}:
                connection.execute("DELETE FROM host_identities WHERE operation_id=? AND state='pending'", (operation_id,))
                connection.execute("DELETE FROM devices WHERE operation_id=? AND state='pending'", (operation_id,))

    def revoke_host_identity(self, device: str) -> bool:
        """Irreversibly block host attestation without revoking the WireGuard peer.

        Called only through the private Watchtower administrative surface.
        Re-enrollment must not silently restore an identity after revocation.
        """
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise ValueError("invalid device")
        with self._transaction() as db:
            self._check_reset(db, device)
            result = db.execute(
                "UPDATE host_identities SET state='revoked' "
                "WHERE device=? AND state='active'", (device,))
        return result.rowcount == 1

    def rotate_host_identity(self, device: str, *, previous_key: str,
                             next_key: str, invitation_token: str,
                             authorized: bool = False) -> str:
        """Private, explicit rotation tied to a newly issued unused invitation.

        No public HTTP route calls this method. WireGuard identity is unchanged.
        The previous key and authorization are retained in an immutable history.
        """
        from .host_identity import validate_public_key
        if not authorized:
            raise EnrollmentRejected("host rotation not authorized")
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise EnrollmentRejected("invalid device")
        old = validate_public_key(previous_key)
        new = validate_public_key(next_key)
        if old == new:
            raise EnrollmentRejected("host key unchanged")
        now = _now()
        with self._transaction() as db:
            invitation = db.execute(
                "SELECT id FROM invitations WHERE token_hash=? AND device=? "
                "AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>?",
                (_digest(invitation_token), device, now),
            ).fetchone()
            identity = db.execute(
                "SELECT * FROM host_identities WHERE device=? AND state='active'",
                (device,),
            ).fetchone()
            peer = db.execute(
                "SELECT public_key FROM devices WHERE device=? AND state='active'",
                (device,),
            ).fetchone()
            if not invitation or not identity or not peer:
                raise EnrollmentRejected("host rotation rejected")
            if peer["public_key"] != identity["wireguard_identity"] or identity["host_public_key"] != old:
                raise EnrollmentRejected("host rotation identity mismatch")
            authorization_id = invitation["id"]
            rotation_id = secrets.token_hex(16)
            db.execute(
                "INSERT INTO host_identity_rotations "
                "(id,device,wireguard_identity,previous_host_public_key,next_host_public_key,"
                "authorization_id,created_at,state) VALUES (?,?,?,?,?,?,?,'committed')",
                (rotation_id, device, peer["public_key"], old, new, authorization_id, now),
            )
            updated = db.execute(
                "UPDATE host_identities SET host_public_key=?, enrollment_binding=?,"
                "created_at=?,valid_until=? WHERE device=? AND state='active' AND host_public_key=?",
                (new, hashlib.sha256(authorization_id.encode("ascii")).hexdigest(),
                 now, (datetime.now(timezone.utc) + timedelta(days=365)).isoformat(),
                 device, old),
            )
            if updated.rowcount != 1:
                raise EnrollmentRejected("host rotation rejected")
            db.execute("UPDATE invitations SET consumed_at=? WHERE id=?", (now, authorization_id))
        return rotation_id

    def pending(self) -> list[dict]:
        with self._connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM operations WHERE state NOT IN ('committed','rolled_back') ORDER BY created_at")]

    def inspection_snapshot(self) -> dict:
        """Read-only private export; never exposed by the public HTTP handler."""
        from .node_inspection import registry_snapshot
        return registry_snapshot(self)

    def status(self) -> dict:
        with self._connect() as connection:
            return {"invitations": connection.execute("SELECT count(*) FROM invitations WHERE consumed_at IS NULL AND revoked_at IS NULL").fetchone()[0], "devices": connection.execute("SELECT count(*) FROM devices WHERE state='active'").fetchone()[0], "pending_operations": connection.execute("SELECT count(*) FROM operations WHERE state NOT IN ('committed','rolled_back')").fetchone()[0]}


