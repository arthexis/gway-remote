"""Explicit, local Watchtower LCD/Sound credential provisioning.

The privileged caller supplies the existing registry and protected grant path.
Never print credentials. Existing incomplete or revoked state fails closed.
"""
import json
import os
from pathlib import Path
import stat
import tempfile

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


def provision(*, database, policy, directory, uid, gid, allow_issue=False):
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
        if BearerVerifier(database).lcd_sound_principal(token) != existing[0]:
            raise PermissionError("existing credential invalid or revoked")
        return False
    if not allow_issue:
        raise PermissionError("initial issuance requires explicit approval")
    registry = BearerRegistry(database)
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
        registry.revoke(key)
        raise
    return True
