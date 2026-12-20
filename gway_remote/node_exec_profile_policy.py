"""Independent root-controlled opt-in for experimental execution profiles.

A missing policy denies all profiles. The same format is evaluated
independently at Watchtower and the target node. Only an explicitly invoked
root-local operator operation may publish an opt-in; no install enables it.
"""
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import tempfile

from .node_exec_contract import (PROFILE_POLICY, EXPERIMENTAL_RUNTIME_PROFILES,
                                 experimental_runtime_seconds, RELAY_ONLY_NODE,
                                 validate_command)


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate runtime profile policy key")
        obj[key] = value
    return obj


def _validate(policy):
    if type(policy) is not dict or set(policy) != {"nodes"} or type(policy["nodes"]) is not dict:
        raise ValueError("invalid runtime profile policy")
    if len(policy["nodes"]) > 32:
        raise ValueError("too many runtime profile policy nodes")
    for name, profiles in policy["nodes"].items():
        validate_command(name, "true")
        if name == RELAY_ONLY_NODE or type(profiles) is not list or len(profiles) > 2:
            raise ValueError("invalid runtime profile policy entry")
        for profile in profiles:
            experimental_runtime_seconds(profile)
        if len(set(profiles)) != len(profiles):
            raise ValueError("duplicate runtime profile")
    return policy


def _read(path, *, expected_uid=0):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"nodes": {}}, None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or info.st_mode & 0o022 or info.st_size > 8192 or info.st_nlink != 1):
            raise PermissionError("untrusted runtime profile policy")
        raw = stream.read(8193)
        if len(raw) > 8192:
            raise PermissionError("oversized runtime profile policy")
    return _validate(json.loads(raw, object_pairs_hook=_unique_object)), info


def allowed_profiles(node, *, path=None):
    validate_command(node, "true")
    if node == RELAY_ONLY_NODE:
        return {}
    policy, _ = _read(Path(PROFILE_POLICY if path is None else path))
    return {p: EXPERIMENTAL_RUNTIME_PROFILES[p] for p in policy["nodes"].get(node, [])}


def _same_file(path, previous):
    try:
        now = path.lstat()
    except FileNotFoundError:
        return previous is None
    return previous is not None and (
        now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns, now.st_ctime_ns
    ) == (
        previous.st_dev, previous.st_ino, previous.st_size,
        previous.st_mtime_ns, previous.st_ctime_ns
    )


def _enable_standard(node, path, *, expected_uid=0):
    """Serialize trusted root-local writers and preserve every existing entry."""
    validate_command(node, "true")
    if not re.fullmatch(r"gway-[0-9]+", node) or os.geteuid() != expected_uid:
        raise PermissionError("root-local numbered-node profile opt-in required")
    path = Path(path)
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != expected_uid
            or directory.st_mode & 0o022):
        raise PermissionError("untrusted runtime profile directory")
    lock_path = path.with_name("." + path.name + ".lock")
    lock = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lock)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise PermissionError("untrusted runtime profile lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not _same_file(lock_path, info):
            raise PermissionError("runtime profile lock changed")
        policy, previous = _read(path, expected_uid=expected_uid)
        profiles = policy["nodes"].setdefault(node, [])
        if "standard" in profiles:
            return False
        profiles.append("standard")
        raw = (json.dumps(_validate(policy), sort_keys=True, indent=2) + "\n").encode("utf-8")
        if len(raw) > 8192:
            raise ValueError("oversized runtime profile policy")
        fd, temporary = tempfile.mkstemp(prefix=".profile-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                if previous is not None:
                    os.fchown(stream.fileno(), previous.st_uid, previous.st_gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(previous.st_mode) if previous else 0o644)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if not _same_file(path, previous):
                raise RuntimeError("runtime profile policy changed during transaction")
            # All cooperating writers serialize on the root-owned lock.
            # A single replacement avoids publishing a multi-link file even
            # briefly, and a crash leaves either complete document.
            os.replace(temporary, path)
            dir_fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return True
    finally:
        os.close(lock)


def enable_standard(node):
    """Explicit operator-only mutation; never called by MCP or installation."""
    return _enable_standard(node, Path(PROFILE_POLICY))
