"""One-off preservation of the observed pre-Windows owner. Never import its code."""

from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from . import enrollment_package as package


def require(ok):
    if not ok:
        raise RuntimeError("quarantine inventory or preservation check failed")


def identity(info):
    # Reads can advance atime. Bind content changes, identity and permissions.
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _scan(root, expected, owner, leases, copies=None):
    package._check_parent(root.parent, owner)
    require(root.resolve(strict=True) == root)
    records = {}
    retained = {}
    protected = {}
    writable = set()
    caches = {}
    device = root.parent.stat().st_dev

    def visit(path):
        key = str(path.relative_to(root))
        info = path.lstat()
        mode = info.st_mode
        require(info.st_uid == owner and info.st_dev == device and not mode & 0o7002)
        if stat.S_ISDIR(mode):
            require(not mode & 0o020)
            require(key in {".", "cli", "data", "__pycache__", "cli/__pycache__"})
            # RENAME_EXCHANGE changes the root directory ctime.
            records[key + "/"] = identity(info)[:-1] if path == root else identity(info)
            children = list(path.iterdir())
            require(children)
            for child in children:
                visit(child)
            require(identity(info) == identity(path.lstat()))
            return

        require(stat.S_ISREG(mode) and info.st_nlink == 1 and info.st_size <= 8 * 1024 * 1024)
        cache = path.parent.name == "__pycache__"
        if cache:
            require(re.fullmatch(r"[\w]+\.cpython-\d+(?:\.opt-\d+)?\.pyc", path.name))
            caches[key] = str((path.parent.parent / (path.name.split(".")[0] + ".py")).relative_to(root))
        else:
            require(key in expected or key in package.RETIRED)
        mutable = bool(mode & 0o020)
        if mutable:
            require(cache or key in package.RETIRED)
            writable.add(key)
            require(len(writable) <= 7)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME), "rb") as stream:
            require(identity(os.fstat(stream.fileno())) == identity(info))
            if mutable and leases is not None:
                # Linux refuses a read lease with an outstanding writer. A break
                # request terminates the helper (SIGIO) with the boot fence held.
                fd = os.dup(stream.fileno())
                leases.callback(os.close, fd)
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
            data = stream.read(info.st_size + 1)
            require(len(data) == info.st_size and identity(os.fstat(stream.fileno())) == identity(info))
        require(identity(path.lstat()) == identity(info))
        checksum = hashlib.sha256(data).hexdigest()
        records[key] = identity(info) + [checksum]
        if mutable and copies is not None:
            # Independent recovery bytes even if a directory descriptor survives
            # the exchange. Never create an importable file from rejected bytes.
            _save(copies / (hashlib.sha256(key.encode()).hexdigest() + ".bin"), data)
        if not cache and not mutable:
            if key in package.RETIRED:
                require(checksum == package.RETIRED[key])
                protected[key] = checksum
            else:
                retained[key] = checksum

    visit(root)
    require(package.digest(retained) == package.BASELINE)
    require(protected == APPROVED)
    require(len(writable) == 7 and len(writable.intersection(package.RETIRED)) == 3)
    require(len({Path(key).parent for key in writable.intersection(caches)}) == 1)
    for key, sibling in caches.items():
        require(sibling in records and (key not in writable or sibling in retained))
    return records


# Exactly the seven protected matches from the admitted inspection.
APPROVED = {key: package.RETIRED[key] for key in (
    "android_rc_precreate.py", "box_capture_scope.py", "box_rehearsal.py",
    "box_writer_runtime.py", "github_read_mcp.py", "github_workflows_mcp.py",
    "maintenance_fence_effect_inventory.py",
)}


def _save(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    require(path.read_bytes() == data)


def _ticket(source, installed, owner=0):
    expected = package.inventory(source)
    with ExitStack() as leases:
        return package.digest([expected, _scan(installed, expected, owner, leases)])


def _exchange(source, installed, approved, owner=0):
    expected = package.inventory(source)
    with ExitStack() as leases:
        original = _scan(installed, expected, owner, leases)
        require(package.digest([expected, original]) == approved)
        private = Path(tempfile.mkdtemp(prefix=".enrollment-quarantine-", dir=installed.parent))
        require(private.stat().st_uid == owner and stat.S_IMODE(private.stat().st_mode) == 0o700)
        require(_scan(installed, expected, owner, None, private) == original)
        _save(private / "manifest.json", json.dumps(original, sort_keys=True).encode())
        package.sync_dir(private)
        package.sync_dir(installed.parent)
        saved = package._stage(source, installed, expected, private)
        require(package.inventory(source) == expected and package.inventory(saved, owner) == expected)
        require(_scan(installed, expected, owner, None) == original)
        package._swap(saved, installed)
        require(_scan(saved, expected, owner, None) == original)
        require(package.inventory(installed, owner) == expected == package.inventory(source))
        return saved


def ticket(source, installed, owner=0):
    try:
        return _ticket(source, installed, owner)
    except OSError:
        raise OSError("quarantine inventory or lease unavailable") from None


def exchange(source, installed, approved, owner=0):
    try:
        return _exchange(source, installed, approved, owner)
    except OSError:
        raise OSError("quarantine exchange failed under fence") from None
