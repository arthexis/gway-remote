"""Root-console-only binding of existing dedicated request principals.

No issuance, plaintext credentials, delegation, permission changes outside the
private grant snapshot, or network-facing administration.
"""
import fcntl
import grp
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time

from .lcd_sound_grant_store import load_operator_grants
from .mcp_bearer import _lookup
from .operator_requests import _principal
from .operator_requests_http import GRANTS, PUBLISH, RESPOND, MOBILE_OPERATOR, validate_grants
from .activity_feed_http import load_feed_grants

REGISTRY = Path("/var/lib/gway-mcp-auth/credentials.sqlite3")


def _root_scope(registry, identity, scope):
    row = _lookup(registry, identity)
    if row is None or row[1] != scope or row[2] <= int(time.time()) or row[3] is not None:
        raise PermissionError("active exact-scope credential required")
    with sqlite3.connect(registry.resolve().as_uri() + "?mode=ro", uri=True, timeout=3) as db:
        if db.execute("SELECT 1 FROM delegations WHERE key_id=?", (identity,)).fetchone():
            raise PermissionError("root credential required")


def bind_requests(producer, responder, *, registry=REGISTRY, grants_path=GRANTS, local_reply=False):
    if os.geteuid() != 0:
        raise PermissionError("root console required")
    producer = _principal(producer)
    responder = MOBILE_OPERATOR if responder == "mobile" else _principal(responder)
    if local_reply and responder != MOBILE_OPERATOR:
        raise ValueError("local replies require mobile inbox binding")
    if producer == responder:
        raise ValueError("distinct principals required")
    registry, grants_path = Path(registry), Path(grants_path)
    parent = grants_path.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("unsafe grant directory")
    lock = parent / ".operator-requests-enrollment.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError("unsafe enrollment lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _bind(producer, responder, registry, grants_path, local_reply=local_reply)
    finally:
        os.close(fd)


def _bind(producer, responder, registry, grants_path, *, local_reply=False):
    if responder == MOBILE_OPERATOR:
        _root_scope(registry, producer, "gway:feed-publish")
        feed = load_feed_grants().get(producer, {})
        if feed.get("enabled") is not True or feed.get("source") != "/nodes/gway-001" or "gway-001" not in feed.get("nodes", []):
            raise PermissionError("only enrolled gway-001 Feed producer is eligible")
    else:
        _root_scope(registry, producer, PUBLISH)
        _root_scope(registry, responder, RESPOND)
    grants = validate_grants(load_operator_grants(grants_path, reject_duplicates=True))
    wanted = {producer: {"enabled": True, "role": "producer", "responder": responder},
              responder: {"enabled": True, "role": "responder"}}
    if local_reply:
        wanted[producer]["local_reply"] = True
    for key, rule in wanted.items():
        if key in grants and grants[key] != rule:
            raise PermissionError("existing binding differs; explicit revocation/review required")
    if all(grants.get(key) == rule for key, rule in wanted.items()):
        return False
    updated = validate_grants({**grants, **wanted})
    group = grp.getgrnam("gway-mcp-read").gr_gid
    fd, name = tempfile.mkstemp(prefix=".operator-requests-", dir=grants_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchown(stream.fileno(), 0, group)
            os.fchmod(stream.fileno(), 0o640)
            json.dump({"schema": 1, "grants": updated}, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, grants_path)
        dirfd = os.open(grants_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return True
    finally:
        if os.path.exists(name):
            os.unlink(name)
