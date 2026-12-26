"""Bundled in the reviewed Watchtower Odoo reader SSH entry points."""
import fcntl
import os
from pathlib import Path
import pwd
import stat


def _reader_directory(home, uid):
    directory = home / ".odoo-watchtower-reader"
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        held = os.fstat(fd)
        if held.st_uid != uid or stat.S_IMODE(held.st_mode) != 0o700:
            raise PermissionError("unsafe reader state directory")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(held, directory.lstat()):
            raise PermissionError("reader directory changed")
        return fd
    except BaseException:
        os.close(fd)
        raise


def reader_transaction():
    operator = pwd.getpwuid(os.geteuid())
    if operator.pw_name != "ubuntu":
        raise PermissionError("unexpected Odoo reader publisher")
    # The one-shot publisher retains this fd until exit, including rollback.
    return _reader_directory(Path(operator.pw_dir), operator.pw_uid)
