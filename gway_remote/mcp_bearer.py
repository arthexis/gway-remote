"""Console-issued scoped bearer credentials for the read-only MCP gateway.

The SQLite registry is local to Watchtower. No shell execution or broad GWAY
operation resolution is exposed. Production routing remains separately gated.
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

SCOPES = frozenset({"gway:read", "gway:execute", "gway:lcd-sound", "gway:feed-publish"})
REQUEST_SCOPES = frozenset({"gway:request-publish", "gway:feed-respond"})
COMBINED_SCOPE = "gway:execute gway:read"  # Legacy wire/storage compatibility
OPERATOR_SCOPE = "gway:execute"
OBSERVER_SCOPE = "gway:observer"  # Internal storage only. Never advertise or delegate.
PROBE_SCOPE = "gway:health-probe"
PROBE_CLIENT = "gway-health-probe-001"


def _verification_scope(stored, required):
    # An observer authenticates reads but cannot mint descendants or link OAuth.
    if stored == OBSERVER_SCOPE:
        return required == "gway:read"
    return _scope_grants(stored, required)


def _scope_grants(stored, required):
    """Canonical operator grants both operations; service scopes stay narrow."""
    if PROBE_SCOPE in (stored, required):
        return stored == required == PROBE_SCOPE
    if required in {"gway:lcd-sound", "gway:feed-publish"} | REQUEST_SCOPES:
        return stored == required
    return (required in SCOPES and (stored == required or (stored == COMBINED_SCOPE and required in ("gway:read", "gway:execute")) or
                (stored == OPERATOR_SCOPE and required == "gway:read"))
            or required == COMBINED_SCOPE and stored in (COMBINED_SCOPE, OPERATOR_SCOPE))

def _canonical_operator_grant(scope, parent_scope):
    """Normalize generic grants only when the parent already grants execution."""
    if scope in {"gway:read", OPERATOR_SCOPE, COMBINED_SCOPE} and _scope_grants(parent_scope, OPERATOR_SCOPE):
        return OPERATOR_SCOPE
    return scope


TOKEN_PREFIX = "gwr_"
REFRESH_PREFIX = "gwf_"
DEFAULT_LIFETIME = 30 * 86400


def _digest(secret):
    return hashlib.sha256(secret.encode("ascii")).digest()


class BearerRegistry:
    def __init__(self, path):
        self.path = Path(path)

    def _db(self):
        if self.path.is_symlink():
            raise ValueError("unsafe_registry_path")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        if self.path.exists() and (not self.path.is_file() or self.path.stat().st_mode & 0o007):
            raise ValueError("unsafe_registry_permissions")
        con = sqlite3.connect(self.path, timeout=10)
        try:
            os.chmod(self.path, 0o640)
            con.execute("""CREATE TABLE IF NOT EXISTS credentials (
                key_id TEXT PRIMARY KEY, digest BLOB NOT NULL,
                scope TEXT NOT NULL, expires_at INTEGER NOT NULL,
                revoked_at INTEGER)""")
            con.execute("CREATE TABLE IF NOT EXISTS delegations (key_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL)")
            con.execute("""CREATE TABLE IF NOT EXISTS oauth_refresh (
                key_id TEXT PRIMARY KEY, digest BLOB NOT NULL,
                family_id TEXT NOT NULL, client_id TEXT NOT NULL,
                scope TEXT NOT NULL, expires_at INTEGER NOT NULL,
                consumed_at INTEGER)""")
            con.execute("""CREATE TABLE IF NOT EXISTS operator_identity (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                principal TEXT NOT NULL UNIQUE, passkey_principal TEXT NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS operator_credentials (
                key_id TEXT PRIMARY KEY, principal TEXT NOT NULL,
                FOREIGN KEY(key_id) REFERENCES credentials(key_id),
                FOREIGN KEY(principal) REFERENCES operator_identity(principal))""")
            # Normalize generic human operator lineages. Dedicated service
            # scopes are not rewritten; historical root identities remain distinct.
            con.commit()
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TABLE IF NOT EXISTS credential_scope_provenance (key_id TEXT PRIMARY KEY, original_scope TEXT NOT NULL)")
            con.execute("""INSERT OR IGNORE INTO credential_scope_provenance
                SELECT key_id, scope FROM credentials WHERE scope IN (\'gway:read\',\'gway:execute\',\'gway:execute gway:read\')""")
            con.execute("""WITH RECURSIVE operator_keys(key_id) AS (
                SELECT key_id FROM credentials WHERE scope IN ('gway:read','gway:execute','gway:execute gway:read')
                  AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=credentials.key_id)
                UNION
                SELECT d.key_id FROM delegations d JOIN operator_keys o
                    ON d.parent_id=o.key_id
                JOIN credentials c ON c.key_id=d.key_id
                WHERE c.scope IN ('gway:read','gway:execute','gway:execute gway:read')
            )
            UPDATE credentials SET scope='gway:execute'
            WHERE key_id IN (SELECT key_id FROM operator_keys)
              AND scope IN ('gway:read','gway:execute gway:read')""")
            con.execute("""WITH RECURSIVE operator_keys(key_id) AS (
                SELECT key_id FROM credentials WHERE scope IN ('gway:read','gway:execute','gway:execute gway:read')
                  AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=credentials.key_id)
                UNION
                SELECT d.key_id FROM delegations d JOIN operator_keys o
                    ON d.parent_id=o.key_id
                JOIN credentials c ON c.key_id=d.key_id
                WHERE c.scope='gway:execute'
            )
            UPDATE oauth_refresh SET scope='gway:execute'
            WHERE family_id IN (SELECT key_id FROM operator_keys)
              AND scope IN ('gway:read','gway:execute gway:read')""")
            con.commit()
        except Exception:
            con.close()
            raise
        return con

    def operator_identity(self):
        """Read-only discovery of the explicitly enrolled human operator."""
        return _operator_identity(self.path)

    def initialize_operator(self, *, principal, passkey_principal, operator_approved=False):
        """One-time trusted-console migration anchored to an existing execute root.

        The administrator independently verifies historical receipt ownership and
        the Arthexis owner association before enrollment. This does not modify
        the anchor, grant scopes, or remap any existing credential.
        """
        if operator_approved is not True:
            raise PermissionError("direct_administrator_approval_required")
        if (type(principal) is not str or re.fullmatch(r"[0-9a-f]{24}", principal) is None
                or type(passkey_principal) is not str
                or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", passkey_principal) is None):
            raise ValueError("invalid_operator_identity")
        with self._db() as con:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT 1 FROM operator_identity").fetchone():
                raise ValueError("operator_identity_already_initialized")
            anchor = con.execute(
                "SELECT COALESCE((SELECT original_scope FROM credential_scope_provenance p WHERE p.key_id=credentials.key_id), scope) FROM credentials WHERE key_id=? AND NOT EXISTS "
                "(SELECT 1 FROM delegations WHERE key_id=?)", (principal, principal)).fetchone()
            if not anchor or anchor[0] not in ("gway:execute", COMBINED_SCOPE):
                raise ValueError("operator_anchor_not_execute_root")
            con.execute("INSERT INTO operator_identity VALUES (1, ?, ?)",
                        (principal, passkey_principal))

    def issue_operator(self, *, lifetime=DEFAULT_LIFETIME, operator_approved=False,
                       passkey_principal=None, adopt_existing_root=None):
        """Issue the single operator credential; initialize its identity if needed.

        An existing unique execute root is preserved automatically. Multiple
        historical roots are ambiguous: never combine their receipt ownership.
        A trusted local operator can select the existing owner-associated root
        during first issuance only. No passkey is required at the local console.
        """
        if operator_approved is not True:
            raise PermissionError("direct_administrator_approval_required")
        if type(lifetime) is not int or not 60 <= lifetime <= 30 * 86400:
            raise ValueError("invalid_lifetime")
        if adopt_existing_root is not None and (type(adopt_existing_root) is not str
                or re.fullmatch(r"[0-9a-f]{24}", adopt_existing_root) is None):
            raise ValueError("invalid_operator_anchor")
        if passkey_principal is not None and (type(passkey_principal) is not str
                or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", passkey_principal) is None):
            raise ValueError("invalid_passkey_principal")
        with self._db() as con:
            con.execute("BEGIN IMMEDIATE")
            identity = con.execute(
                "SELECT principal,passkey_principal FROM operator_identity WHERE singleton=1").fetchone()
            if identity is None:
                candidates = con.execute(
                    "SELECT c.key_id FROM credentials c WHERE COALESCE((SELECT p.original_scope FROM credential_scope_provenance p WHERE p.key_id=c.key_id), c.scope) IN (?,?) "
                    "AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=c.key_id) "
                    "ORDER BY c.key_id LIMIT 2", ("gway:execute", COMBINED_SCOPE)).fetchall()
                if adopt_existing_root is not None:
                    if not con.execute(
                        "SELECT 1 FROM credentials c WHERE c.key_id=? AND COALESCE((SELECT p.original_scope FROM credential_scope_provenance p WHERE p.key_id=c.key_id), c.scope) IN (?,?) "
                        "AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=c.key_id)",
                        (adopt_existing_root, "gway:execute", COMBINED_SCOPE)).fetchone():
                        raise ValueError("operator_anchor_not_execute_root")
                    principal = adopt_existing_root
                elif len(candidates) > 1:
                    raise ValueError("operator_history_ambiguous")
                else:
                    principal = candidates[0][0] if candidates else secrets.token_hex(12)
                identity = (principal, passkey_principal or "")
                con.execute("INSERT INTO operator_identity VALUES (1, ?, ?)", identity)
            elif adopt_existing_root is not None:
                raise ValueError("operator_identity_already_initialized")
            elif passkey_principal is not None:
                if identity[1] and passkey_principal != identity[1]:
                    raise PermissionError("operator_identity_unavailable")
                if not identity[1]:
                    # Only the already-authorized signed issuer invokes this
                    # path. Console issuance never needs an enrolled passkey.
                    con.execute("UPDATE operator_identity SET passkey_principal=? WHERE singleton=1",
                                (passkey_principal,))
            key_id = secrets.token_hex(12)
            secret = secrets.token_urlsafe(32)
            con.execute("INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)",
                        (key_id, _digest(secret), OPERATOR_SCOPE, int(time.time()) + lifetime))
            con.execute("INSERT INTO operator_credentials VALUES (?, ?)", (key_id, identity[0]))
        return TOKEN_PREFIX + key_id + "_" + secret

    def is_operator_parent(self, credential):
        if not (self.verify(credential, required_scope="gway:read")
                and self.verify(credential, required_scope="gway:execute")):
            return False
        key_id = credential.split("_", 2)[1]
        return _operator_principal(self.path, key_id) is not None

    def issue(self, *, scope="gway:read", lifetime=DEFAULT_LIFETIME, parent_id=None, operator_approved=False):
        if scope not in SCOPES | REQUEST_SCOPES or not isinstance(lifetime, int) or not 60 <= lifetime <= 90 * 86400:
            raise ValueError("invalid_scope_or_lifetime")
        # Never let existing OAuth/delegation code mint execute credentials.
        # Only an explicit trusted console path may opt in.
        if scope in {"gway:execute", "gway:lcd-sound", "gway:feed-publish"} | REQUEST_SCOPES and operator_approved is not True and parent_id is None:
            raise PermissionError("execution scope requires direct operator issuance")
        expires_at = int(time.time()) + lifetime
        if parent_id is not None:
            parent = _lookup(self.path, parent_id)
            if not parent or parent[3] is not None or parent[2] <= int(time.time()) or not _scope_grants(parent[1], scope):
                raise ValueError("invalid_parent_credential")
            expires_at = min(expires_at, parent[2])
            scope = _canonical_operator_grant(scope, parent[1])
        key_id = secrets.token_hex(12)
        secret = secrets.token_urlsafe(32)
        credential = TOKEN_PREFIX + key_id + "_" + secret
        with self._db() as con:
            con.execute("INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)",
                        (key_id, _digest(secret), scope, expires_at))
            if parent_id is not None:
                con.execute("INSERT INTO delegations VALUES (?, ?)", (key_id, parent_id))
        return credential


    def issue_observer(self, *, lifetime, operator_approved=False):
        """Keep service observers outside legacy human credential migration."""
        if operator_approved is not True:
            raise PermissionError("direct_administrator_approval_required")
        if type(lifetime) is not int or not 8 * 86400 <= lifetime <= 89 * 86400:
            raise ValueError("invalid_observer_lifetime")
        key_id = secrets.token_hex(12)
        secret = secrets.token_urlsafe(32)
        with self._db() as con:
            con.execute("INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)",
                        (key_id, _digest(secret), OBSERVER_SCOPE, int(time.time()) + lifetime))
        return TOKEN_PREFIX + key_id + "_" + secret

    def issue_health_probe(self, *, lifetime=3600, operator_approved=False):
        """Dedicated issuance API only; not a generic grant or OAuth scope."""
        if operator_approved is not True:
            raise PermissionError('direct_administrator_approval_required')
        if type(lifetime) is not int or not 60 <= lifetime <= 3600:
            raise ValueError('invalid_probe_lifetime')
        key_id = secrets.token_hex(12)
        secret = secrets.token_urlsafe(32)
        with self._db() as con:
            con.execute('INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)',
                        (key_id, _digest(secret), PROBE_SCOPE, int(time.time()) + lifetime))
        return TOKEN_PREFIX + key_id + '_' + secret

    def issue_health_probe_pair(self, *, lifetime=30*86400, operator_approved=False):
        if operator_approved is not True:
            raise PermissionError('direct_administrator_approval_required')
        if type(lifetime) is not int or not 3600 <= lifetime <= 30*86400:
            raise ValueError('invalid_probe_lifetime')
        now=int(time.time())
        with self._db() as con:
            parent=secrets.token_hex(12)
            con.execute('INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)',(parent,_digest(secrets.token_urlsafe(32)),PROBE_SCOPE,now+lifetime))
            family,_=_store_oauth_credential(con,PROBE_SCOPE,now+lifetime,parent)
            _,access=_store_oauth_credential(con,PROBE_SCOPE,now+3600,family)
            refresh=_store_oauth_refresh(con,family,PROBE_CLIENT,PROBE_SCOPE,now+lifetime)
        return {'parent_id':parent,'parent_expires_at':now+lifetime,'client_id':PROBE_CLIENT,'access_token':access,'refresh_token':refresh,'expires_at':now+3600,'refresh_state':'ready'}

    def issue_combined(self, *, lifetime=86400, operator_approved=False):
        """Issue one explicitly approved, combined read+execute parent token.

        The plaintext is returned once; only a digest is persisted. This method
        must only be invoked by Watchtower's verified administrative issuer.
        """
        if operator_approved is not True:
            raise PermissionError("direct_administrator_approval_required")
        if type(lifetime) is not int or not 60 <= lifetime <= 30 * 86400:
            raise ValueError("invalid_lifetime")
        key_id = secrets.token_hex(12)
        secret = secrets.token_urlsafe(32)
        with self._db() as con:
            con.execute("INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)",
                        (key_id, _digest(secret), COMBINED_SCOPE, int(time.time()) + lifetime))
        return TOKEN_PREFIX + key_id + "_" + secret

    def issue_oauth_pair(self, *, parent_id, scope, client_id, expected_operator_mode=None):
        """Mint access and rotating refresh tokens bound to a hidden revocable family."""
        if scope not in SCOPES | {COMBINED_SCOPE} or not isinstance(client_id, str) or not client_id or client_id == PROBE_CLIENT:
            raise ValueError("invalid_grant")
        now = int(time.time())
        parent = _lookup(self.path, parent_id)
        if not parent or not _scope_grants(parent[1], scope) or parent[2] <= now or parent[3] is not None:
            raise ValueError("invalid_grant")
        with self._db() as con:
            con.execute("BEGIN IMMEDIATE")
            if expected_operator_mode is not None:
                identity = con.execute(
                    "SELECT principal FROM operator_identity WHERE singleton=1").fetchone()
                if bool(identity) != expected_operator_mode:
                    raise ValueError("invalid_grant")
                if expected_operator_mode and (scope not in (OPERATOR_SCOPE, COMBINED_SCOPE) or not con.execute(
                        "SELECT 1 FROM operator_credentials WHERE key_id=? AND principal=?",
                        (parent_id, identity[0])).fetchone()):
                    raise ValueError("invalid_grant")
            parent = _lookup(self.path, parent_id)
            if not parent or not _scope_grants(parent[1], scope) or parent[2] <= now or parent[3] is not None:
                raise ValueError("invalid_grant")
            # Canonicalize only after validating the requested grant and parent.
            scope = _canonical_operator_grant(scope, parent[1])
            family_id, _ = _store_oauth_credential(con, scope, parent[2], parent_id)
            _, access = _store_oauth_credential(
                con, scope, min(now + 3600, parent[2]), family_id)
            refresh = _store_oauth_refresh(con, family_id, client_id, scope, parent[2])
        return {"access_token": access, "refresh_token": refresh,
                "token_type": "Bearer", "expires_in": max(0, min(now + 3600, parent[2]) - now),
                "scope": scope}

    def rotate_oauth_refresh(self, *, token, client_id):
        """One-use refresh rotation; verified replay revokes all family access tokens."""
        if not isinstance(token, str) or not isinstance(client_id, str):
            raise ValueError("invalid_grant")
        parts = token.split("_", 2)
        if len(parts) != 3 or parts[0] != "gwf" or len(parts[1]) != 24:
            raise ValueError("invalid_grant")
        try:
            int(parts[1], 16)
            digest = _digest(parts[2])
        except (ValueError, UnicodeError):
            raise ValueError("invalid_grant") from None
        now = int(time.time())
        replay = False
        with self._db() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT digest,family_id,client_id,scope,expires_at,consumed_at "
                "FROM oauth_refresh WHERE key_id=?", (parts[1],)).fetchone()
            if (not row or not hmac.compare_digest(row[0], digest)
                    or row[2] != client_id or row[4] <= now
                    or (row[3] == PROBE_SCOPE) != (client_id == PROBE_CLIENT)):
                raise ValueError("invalid_grant")
            if row[5] is not None:
                con.execute("UPDATE credentials SET revoked_at=? "
                            "WHERE key_id=? AND revoked_at IS NULL", (now, row[1]))
                replay = True
            else:
                family = _lookup(self.path, row[1])
                if (not family or family[1] != row[3] or
                        family[2] <= now or family[3] is not None):
                    raise ValueError("invalid_grant")
                changed = con.execute("UPDATE oauth_refresh SET consumed_at=? "
                    "WHERE key_id=? AND consumed_at IS NULL", (now, parts[1]))
                if changed.rowcount != 1:
                    raise ValueError("invalid_grant")
                _, access = _store_oauth_credential(
                    con, row[3], min(now + 3600, row[4]), row[1])
                refresh = _store_oauth_refresh(con, row[1], client_id, row[3], row[4])
        if replay:
            raise ValueError("invalid_grant")
        return {"access_token": access, "refresh_token": refresh,
                "token_type": "Bearer", "expires_in": max(0, min(now + 3600, row[4]) - now),
                "scope": row[3]}

    def verify(self, credential, *, required_scope="gway:read"):
        if required_scope not in SCOPES | REQUEST_SCOPES | {PROBE_SCOPE} or not isinstance(credential, str):
            return False
        parts = credential.split("_", 2)
        if len(parts) != 3 or parts[0] != "gwr" or len(parts[1]) != 24:
            return False
        try:
            int(parts[1], 16)
            supplied = _digest(parts[2])
        except (UnicodeError, ValueError):
            return False
        try:
            row = _lookup(self.path, parts[1])
        except (OSError, sqlite3.Error, ValueError):
            return False
        return bool(row and row[3] is None and row[2] > int(time.time())
                    and _verification_scope(row[1], required_scope) and hmac.compare_digest(row[0], supplied))

    def revoke(self, key_id):
        if not isinstance(key_id, str) or len(key_id) != 24:
            raise ValueError("invalid_id")
        with self._db() as con:
            return con.execute("UPDATE credentials SET revoked_at=? WHERE key_id=? AND revoked_at IS NULL",
                               (int(time.time()), key_id)).rowcount == 1



def _store_oauth_credential(con, scope, expires_at, parent_id):
    key_id = secrets.token_hex(12)
    secret = secrets.token_urlsafe(32)
    con.execute("INSERT INTO credentials VALUES (?, ?, ?, ?, NULL)",
                (key_id, _digest(secret), scope, expires_at))
    con.execute("INSERT INTO delegations VALUES (?, ?)", (key_id, parent_id))
    return key_id, TOKEN_PREFIX + key_id + "_" + secret


def _store_oauth_refresh(con, family_id, client_id, scope, expires_at):
    key_id = secrets.token_hex(12)
    secret = secrets.token_urlsafe(32)
    con.execute("INSERT INTO oauth_refresh VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (key_id, _digest(secret), family_id, client_id, scope, expires_at))
    return REFRESH_PREFIX + key_id + "_" + secret

def _lookup(path, key_id):
    """Read-only SQLite lookup; never creates files or mutates the registry."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid_registry")
    if path.stat().st_mode & 0o007:
        raise ValueError("unsafe_registry_permissions")
    with sqlite3.connect("file:" + str(path.resolve()) + "?mode=ro", uri=True, timeout=3) as con:
        row = con.execute("SELECT digest,scope,expires_at,revoked_at FROM credentials WHERE key_id=?",
                          (key_id,)).fetchone()
        # Legacy console-only registries have no delegation table. New OAuth
        # credentials retain their proof lineage, so revocation/expiry of any
        # ancestor invalidates descendants even after service restart.
        if not row or not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delegations'").fetchone():
            return row
        seen = set()
        current = key_id
        while True:
            if current in seen or len(seen) >= 32:
                return None
            seen.add(current)
            parent = con.execute("SELECT parent_id FROM delegations WHERE key_id=?", (current,)).fetchone()
            if not parent:
                return row
            current = parent[0]
            ancestor = con.execute("SELECT scope,expires_at,revoked_at FROM credentials WHERE key_id=?", (current,)).fetchone()
            if not ancestor or not _scope_grants(ancestor[0], row[1]) or ancestor[1] <= int(time.time()) or ancestor[2] is not None:
                return None


def _operator_identity(path):
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o007:
        raise ValueError("unsafe_registry_permissions")
    with sqlite3.connect("file:" + str(path.resolve()) + "?mode=ro", uri=True, timeout=3) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operator_identity'").fetchone():
            return None
        return db.execute("SELECT principal,passkey_principal FROM operator_identity WHERE singleton=1").fetchone()


def _operator_principal(path, root):
    """Only new, explicitly issued full roots acquire the stable identity."""
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o007:
        raise ValueError("unsafe_registry_permissions")
    with sqlite3.connect("file:" + str(path.resolve()) + "?mode=ro", uri=True, timeout=3) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operator_credentials'").fetchone():
            return None
        row = db.execute(
            "SELECT o.principal FROM operator_credentials o "
            "JOIN operator_identity i ON i.principal=o.principal "
            "JOIN credentials c ON c.key_id=o.key_id "
            "WHERE o.key_id=? AND c.scope IN (?,?) AND NOT EXISTS "
            "(SELECT 1 FROM delegations d WHERE d.key_id=o.key_id)",
            (root, OPERATOR_SCOPE, COMBINED_SCOPE)).fetchone()
        return row[0] if row else None


class BearerVerifier:
    """Gateway-side capability: verify only; no issue, revoke, or schema creation."""
    def __init__(self, path):
        self.path = Path(path)

    def verify(self, credential, *, required_scope="gway:read"):
        if required_scope not in SCOPES | REQUEST_SCOPES | {PROBE_SCOPE} or not isinstance(credential, str):
            return False
        parts = credential.split("_", 2)
        if len(parts) != 3 or parts[0] != "gwr" or len(parts[1]) != 24:
            return False
        try:
            int(parts[1], 16)
            supplied = _digest(parts[2])
            row = _lookup(self.path, parts[1])
        except (UnicodeError, ValueError, OSError, sqlite3.Error):
            return False
        return bool(row and row[3] is None and row[2] > int(time.time())
                    and _verification_scope(row[1], required_scope) and hmac.compare_digest(row[0], supplied))

    def lcd_sound_principal(self, credential):
        """Stable narrowly scoped source identity; never authorizes MCP tools."""
        if not self.verify(credential, required_scope="gway:lcd-sound"):
            raise PermissionError("LCD/Sound source credential required")
        key_id = credential.split("_", 2)[1]
        with sqlite3.connect("file:" + str(self.path.resolve()) + "?mode=ro",
                             uri=True, timeout=3) as db:
            seen = set()
            current = key_id
            for _ in range(32):
                if current in seen:
                    raise PermissionError("credential delegation cycle")
                seen.add(current)
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delegations'").fetchone():
                    return current
                row = db.execute("SELECT parent_id FROM delegations WHERE key_id=?", (current,)).fetchone()
                if row is None:
                    return current
                current = row[0]
            raise PermissionError("credential delegation depth exceeded")

    def feed_principal(self, credential):
        """Stable feed-only producer identity, independent of MCP execution."""
        if not self.verify(credential, required_scope="gway:feed-publish"):
            raise PermissionError("feed publisher credential required")
        return self._feed_root(credential)

    def request_principal(self, credential, *, scope):
        """Exclusive console-issued request identity, not an OAuth or MCP grant."""
        if scope not in REQUEST_SCOPES or not self.verify(credential, required_scope=scope):
            raise PermissionError("operator request credential required")
        return self._feed_root(credential)

    def _feed_root(self, credential):
        key_id = credential.split("_", 2)[1]
        with sqlite3.connect("file:" + str(self.path.resolve()) + "?mode=ro",
                             uri=True, timeout=3) as db:
            seen = set()
            current = key_id
            for _ in range(32):
                if current in seen:
                    raise PermissionError("credential delegation cycle")
                seen.add(current)
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delegations'").fetchone():
                    return current
                row = db.execute("SELECT parent_id FROM delegations WHERE key_id=?", (current,)).fetchone()
                if row is None:
                    return current
                current = row[0]
            raise PermissionError("credential delegation depth exceeded")

    def health_probe_principal(self, credential):
        """Return stable root identity after complete scoped lineage verification."""
        if not self.verify(credential, required_scope=PROBE_SCOPE):
            raise PermissionError('probe_credential_required')
        current=credential.split('_',2)[1]
        with sqlite3.connect('file:'+str(self.path.resolve())+'?mode=ro',uri=True,timeout=3) as db:
            seen=set()
            for _ in range(32):
                if current in seen: break
                seen.add(current)
                row=db.execute('SELECT scope,expires_at,revoked_at FROM credentials WHERE key_id=?',(current,)).fetchone()
                if not row or row[0]!=PROBE_SCOPE or row[1]<=int(time.time()) or row[2] is not None: break
                parent=db.execute('SELECT parent_id FROM delegations WHERE key_id=?',(current,)).fetchone()
                if not parent:return current
                current=parent[0]
        raise PermissionError('probe_lineage_denied')

    def federated_principal(self, credential, *, scope):
        """Stable identity only after verifying the corresponding OAuth scope."""
        if scope == "execute":
            return self.execution_principal(credential)
        if scope != "read" or not self.verify(credential, required_scope="gway:read"):
            raise PermissionError("read credential required")
        root = self._feed_root(credential)
        return _operator_principal(self.path, root) or root

    def bridge_read_principal(self, credential):
        """Stable operator read binding; retain legacy per-token bridge identity."""
        if not self.verify(credential, required_scope="gway:read"):
            raise PermissionError("read credential required")
        root = self._feed_root(credential)
        return _operator_principal(self.path, root) or credential.split("_", 2)[1]

    def owner_execution_principal(self, credential):
        """Require the already enrolled operator lineage, not a legacy execute root."""
        if not (self.verify(credential, required_scope="gway:read")
                and self.verify(credential, required_scope="gway:execute")):
            raise PermissionError("owner execution credential required")
        principal = _operator_principal(self.path, self._feed_root(credential))
        if principal is None:
            raise PermissionError("owner execution credential required")
        return principal

    def execution_principal(self, credential):
        """Verify the actual credential lineage, then resolve the stable operator ID."""
        if not self.verify(credential, required_scope="gway:execute"):
            raise PermissionError("execute credential required")
        root = self._feed_root(credential)
        return _operator_principal(self.path, root) or root
