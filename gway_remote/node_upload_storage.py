"""Linux staging under the selected installation account. No caller paths."""
from contextlib import ExitStack
import fcntl
import hashlib
from itertools import islice
import os
import pwd
import stat

MAX_TRANSFERS = 8
FREE_FLOOR = 64 * 1024 * 1024
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _home():
    return pwd.getpwuid(os.geteuid()).pw_dir


def _check(fd, directory):
    info = os.fstat(fd)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or (not directory and info.st_nlink != 1)):
        raise PermissionError("unsafe staging object")
    return info


def _directory(stack, parent, name, create):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = os.open(name, DIR, dir_fd=parent)
    stack.callback(os.close, fd)
    _check(fd, True)
    return fd


def _space(fd, size):
    fs = os.fstatvfs(fd)
    return fs.f_bavail * fs.f_frsize >= FREE_FLOOR + size


def stage(args, key, chunk):
    action, size, digest = args["action"], args["size"], args["sha256"]
    begin = action == "begin"
    with ExitStack() as stack:
        home = os.open(_home(), DIR)
        stack.callback(os.close, home)
        info = os.fstat(home)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError("unsafe account home")
        try:
            root = _directory(stack, home, ".gway-uploads", begin)
            directory = _directory(stack, root, key, begin)
        except FileNotFoundError:
            return {"status": "missing"}
        # Serialize only this transfer. A concurrent cancellation can unlink
        # the directory between open and lock, so check its identity again.
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(directory), os.stat(key, dir_fd=root, follow_symlinks=False)):
            raise PermissionError("staging directory changed")
        partial = f"{size}-{digest}.part"
        with os.scandir(directory) as entries:
            names = [item.name for item in islice(entries, 2)]
        if not names:
            if action == "cancel":
                os.rmdir(key, dir_fd=root)
                return {"status": "cancelled"}
            if not begin:
                return {"status": "missing"}
            # Count after atomic mkdir, including concurrent initializations.
            with os.scandir(root) as entries:
                full = any(i >= MAX_TRANSFERS for i, _ in enumerate(entries))
            if full or not _space(root, size):
                os.rmdir(key, dir_fd=root)
                return {"status": "capacity"}
            fd = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            stack.callback(os.close, fd)
            _check(fd, False)
            os.fsync(directory)
            os.fsync(root)
            return {"status": "partial", "offset": 0}
        if names not in ([partial], ["payload"]):
            return {"status": "conflict"}
        done = names == ["payload"]
        flags = os.O_RDONLY if done else os.O_RDWR
        fd = os.open(names[0], flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        offset = _check(fd, False).st_size
        if done or action == "complete":
            if done and action == "append" and os.pread(fd, len(chunk), args["offset"]) != chunk:
                return {"status": "conflict"}
            if offset != size:
                return {"status": "conflict" if done else "incomplete"}
            actual = hashlib.sha256()
            while block := os.read(fd, 256 * 1024):
                actual.update(block)
            if actual.hexdigest() != digest:
                return {"status": "conflict" if done else "digest_mismatch"}
            if not done:
                os.fsync(fd)
                # Linux renameat2 gives atomic no-replace publication.
                _publish(directory, partial)
                os.fsync(directory)
            return {"status": "complete", "offset": size, "path": f".gway-uploads/{key}/payload"}
        if action == "cancel":
            os.unlink(partial, dir_fd=directory)
            os.rmdir(key, dir_fd=root)
            os.fsync(root)
            return {"status": "cancelled"}
        if action == "append":
            start = args["offset"]
            if start < offset:
                if os.pread(fd, len(chunk), start) != chunk:
                    return {"status": "conflict"}
            elif start != offset:
                return {"status": "conflict"}
            else:
                if not _space(fd, len(chunk)):
                    return {"status": "capacity"}
                written = os.pwrite(fd, chunk, start)
                if written != len(chunk):
                    os.ftruncate(fd, start)
                    raise OSError("short upload write")
                offset += written
        return {"status": "partial", "offset": offset}


def _publish(directory, partial):
    import ctypes
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError("atomic publish unavailable")
    if rename(directory, partial.encode(), directory, b"payload", 1):
        raise OSError(ctypes.get_errno(), "upload publication failed")
