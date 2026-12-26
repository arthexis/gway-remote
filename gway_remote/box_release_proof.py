"""Bounded filesystem observations for appliance publication."""
import os
import stat


def require(ok):
    if not ok:
        raise ValueError("release-unverified")


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)


def directory(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and not info.st_mode & 0o022)
    return stamp(info)


def names(path):
    before = directory(path)
    with os.scandir(path) as rows:
        result = []
        for item in rows:
            require(len(result) < 4096)
            result.append(item.name)
    require(directory(path) == before)
    return sorted(result)


def file(path, executable=False):
    directory(path.parent)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
            and before.st_nlink == 1 and not before.st_mode & 0o022)
    if executable:
        require(before.st_mode & 0o100 and before.st_size > 0)
        return stamp(before)
    require(not before.st_mode & 0o077 and 0 < before.st_size <= 65536)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(stamp(os.fstat(fd)) == stamp(before))
        data = stream.read(65537)
        require(stamp(path.lstat()) == stamp(before) and len(data) == before.st_size)
    return data
