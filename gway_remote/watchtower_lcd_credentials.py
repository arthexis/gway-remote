"""Explicit, local Watchtower LCD/Sound credential provisioning.

The privileged caller supplies the existing registry and protected grant path.
Never print credentials. Existing incomplete or revoked state fails closed.
"""
import json
import os
from pathlib import Path
import stat
import sqlite3
import time
import hmac
import hashlib
import re
import tempfile
import pwd
from contextlib import contextmanager

from .lcd_sound_grant_store import load_operator_grants
from .mcp_bearer import BearerRegistry, BearerVerifier

URL = "https://remote.arthexis.com/v1/lcd-sound/event"
GRANT = {"source": "watchtower", "targets": ["gway-001"],
         "operations": ["lcd.notice", "sound.event"], "enabled": True}


def atomic_write(path, data, uid, gid, mode):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def private_read(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or info.st_mode & 0o077 or info.st_nlink != 1
                or info.st_size > 2048):
            raise PermissionError("unsafe sender file")
        return stream.read()


@contextmanager
def registry_identity(database):
    """Use the existing registry owner for mutations; never create a root DB."""
    if os.geteuid() != 0:
        yield
        return
    account = pwd.getpwnam("gway-mcp-gateway")
    info = Path(database).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid or info.st_nlink != 1:
        raise PermissionError("unexpected registry ownership")
    old_gid, old_groups = os.getegid(), os.getgroups()
    try:
        os.initgroups(account.pw_name, account.pw_gid)
        os.setegid(account.pw_gid)
        os.seteuid(account.pw_uid)
        yield
    finally:
        os.seteuid(0)
        os.setegid(old_gid)
        os.setgroups(old_groups)


def provision(*, database, policy, directory, uid, gid, allow_issue=False, allow_rotate=False):
    """Called under an exclusive operator provisioning lock, never per request."""
    directory, policy = Path(directory), Path(policy)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise PermissionError("unsafe sender directory")
    grants = load_operator_grants(policy, reject_duplicates=True)
    token_path = directory / "server-source.token"
    config_path = directory / "server-source.json"
    config = {"schema": 1, "origin": "watchtower", "url": URL,
              "token_file": str(token_path)}
    existing = [key for key, grant in grants.items()
                if isinstance(grant, dict) and grant.get("source") == "watchtower"]
    if os.path.lexists(token_path) or os.path.lexists(config_path) or existing:
        if len(existing) != 1 or grants[existing[0]] != GRANT:
            raise PermissionError("existing source grant requires operator review")
        if json.loads(private_read(config_path, uid)) != config:
            raise PermissionError("existing sender configuration differs")
        token = private_read(token_path, uid).strip()
        key = existing[0]
        match = re.fullmatch(r"gwr_([0-9a-f]{24})_([A-Za-z0-9_-]{20,128})", token)
        if not match or match[1] != key:
            raise PermissionError("sender credential identity differs")
        with sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT digest,scope,expires_at,revoked_at FROM credentials WHERE key_id=?", (key,)).fetchone()
        if (not row or row[1] != "gway:lcd-sound" or row[3] is not None
                or not hmac.compare_digest(row[0], hashlib.sha256(match[2].encode("ascii")).digest())):
            raise PermissionError("existing credential invalid or revoked")
        if row[2] > int(time.time()):
            if BearerVerifier(database).lcd_sound_principal(token) != key:
                raise PermissionError("existing credential lineage invalid")
            return False
        if not allow_rotate:
            raise PermissionError("expired credential requires approved rotation")
        del grants[key]
        allow_issue = True
    if not allow_issue:
        raise PermissionError("initial issuance requires explicit approval")
    registry = BearerRegistry(database)
    with registry_identity(database):
        token = registry.issue(scope="gway:lcd-sound", lifetime=90 * 86400,
                               operator_approved=True)
    key = token.split("_", 2)[1]
    # Publish grant first: interrupted provisioning must not silently reissue.
    grants[key] = GRANT
    try:
        prior = policy.stat()
        atomic_write(policy, json.dumps({"schema": 1, "grants": grants}),
                     prior.st_uid, prior.st_gid, stat.S_IMODE(prior.st_mode))
        atomic_write(token_path, token + "\n", uid, gid, 0o600)
        atomic_write(config_path, json.dumps(config), uid, gid, 0o600)
    except Exception:
        with registry_identity(database):
            registry.revoke(key)
        raise
    return True
