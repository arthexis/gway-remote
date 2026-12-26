"""Watchtower service writer boundary, bundled with reviewed SSH payloads."""
import fcntl
import os
from pathlib import Path
import pwd
import stat


def _gateway_transaction(path, uid, *, wait=False):
    # Match operator-deploy-lock.sh and runtime recovery. Never create a
    # replacement inode, including when the operator installation is missing.
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise PermissionError("unsafe gateway transaction path")
    parent = path.parent.stat()
    if parent.st_uid != uid or parent.st_mode & 0o022:
        raise PermissionError("unsafe gateway transaction directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        held = os.fstat(fd)
        if (not stat.S_ISREG(held.st_mode) or held.st_uid != uid
                or held.st_mode & 0o077 or held.st_nlink != 1):
            raise PermissionError("unsafe gateway transaction descriptor")
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        if not os.path.samestat(held, path.lstat()):
            raise PermissionError("gateway transaction descriptor changed")
        return fd  # Owned by this one-shot publisher through rollback and exit.
    except BaseException:
        os.close(fd)
        raise


def gateway_transaction(*, cleanup=False):
    operator = pwd.getpwnam("ubuntu")
    if os.geteuid() != (0 if cleanup else operator.pw_uid):
        raise PermissionError("unexpected gateway writer")
    path = Path(operator.pw_dir) / ".local/state/gway-remote/deploy.lock"
    return _gateway_transaction(path, operator.pw_uid, wait=cleanup)
