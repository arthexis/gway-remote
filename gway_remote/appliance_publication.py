"""Durable intent of Remote's synchronous appliance publication invokers."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat


COMPONENTS = {"agentops": "gway-agent-ops", "lcd_sound": "gway-lcd-sound"}


def require(ok):
    if not ok:
        raise ValueError("appliance publication unverified")


def identity(lock, stream, mode):
    info = os.fstat(stream.fileno())
    require(lock.resolve(strict=True) == lock and os.path.samestat(lock.lstat(), info)
            and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and info.st_uid == os.geteuid() and not info.st_mode & 0o022)
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    expected = ["FLOCK", "ADVISORY", mode, str(os.getpid()), device, "0", "EOF"]
    require(any(line.startswith("lock:") and line.split()[2:] == expected
                for line in Path(f"/proc/self/fdinfo/{stream.fileno()}").read_text().splitlines()))
    return [info.st_dev, info.st_ino]


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def index(raw, kind):
    def digest(value):
        return hashlib.sha256(value).hexdigest()

    operation = digest(raw)
    generation = digest(b"appliance-invoker-v1:" + raw)
    final = digest(b"verified-installer-return:" + raw)
    return json.dumps(dict(generation=generation, kind=kind,
                           entries=[[1, "direct_install", operation, final]]),
                      sort_keys=True, separators=(",", ":")).encode()


def append(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(fd)
    sync(path.parent)


def begin(directory, name, revision, handle):
    """Before invoking the owner. An exception cannot settle this intent."""
    if name not in COMPONENTS.values():
        return lambda: None
    from .attempts import read_attempt, receipt_path
    lock = receipt_path(directory, name).with_suffix(".lock")
    owner = identity(lock, handle, "WRITE")
    nonce = secrets.token_hex(16)
    started = read_attempt(directory, name)
    require(started["status"] == "started" and started["sha"] == revision.lower())
    data = dict(schema=2, uid=os.geteuid(), node=os.uname().nodename,
                boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(), component=name, revision=revision.lower(), nonce=nonce,
                lock=owner, log=started["log"], started=started["at"])
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    path = directory / (".publication-pending-" + name + "-" + nonce)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(fd)
        original = os.fstat(fd)
    sync(directory)

    from .box_release_proof import directory as fingerprint, file
    journal = directory / (".publication-effects-" + name)
    journal.mkdir(mode=0o700, exist_ok=True)
    sync(directory)
    fingerprint(journal)
    append(journal / (nonce + ".operation"), raw)
    append(journal / (nonce + ".intent"), index(raw, "intent"))
    pinned = fingerprint(journal)

    def returned():
        # Only this invocation can publish its return. Other unresolved
        # generations remain visible even after a subsequent success.
        require(identity(lock, handle, "WRITE") == owner)
        result = read_attempt(directory, name)
        require(result["status"] == "installed" and result["sha"] == revision.lower()
                and result["log"] == started["log"])
        require(os.path.samestat(original, path.lstat()) and path.lstat().st_nlink == 1
                and path.read_bytes() == raw)
        require(fingerprint(journal) == pinned and file(journal / (nonce + ".operation")) == raw
                and file(journal / (nonce + ".intent")) == index(raw, "intent"))
        append(journal / (nonce + ".settled"), index(raw, "settled"))
        os.replace(path, directory / (".publication-returned-" + name))
        sync(directory)

    return returned


def inspect(directory, app, revision, stream):
    """A synchronous return is checked against current independent release evidence."""
    from .box_release_proof import file, names
    name = COMPONENTS[app]
    from .attempts import receipt_path
    key = identity(receipt_path(directory, name).with_suffix(".lock"), stream, "READ")
    require(not any(p.startswith(".publication-pending-" + name + "-") for p in names(directory)))
    data = file(directory / (".publication-returned-" + name))
    row = json.loads(data)
    require(json.dumps(row, sort_keys=True, separators=(",", ":")).encode() == data
            and set(row) == {"schema", "uid", "node", "boot", "component", "revision", "nonce", "lock", "log", "started"}
            and row["uid"] == os.geteuid() and row["node"] == os.uname().nodename
            and re.fullmatch(r"[a-f0-9-]{36}", row["boot"])
            and row["schema"] == 2 and row["component"] == name and row["lock"] == key
            and re.fullmatch("[0-9a-f]{32}", row["nonce"]) and row["revision"] == revision)
    journal = directory / (".publication-effects-" + name)
    prefix = row["nonce"] + "."
    require(file(journal / (prefix + "operation")) == data)
    for kind in ("intent", "settled"):
        require(file(journal / (prefix + kind)) == index(data, kind))
    attempt = json.loads(file(receipt_path(directory, name)))[name]
    require(attempt["status"] == "installed" and attempt["sha"] == revision
            and attempt["log"] == row["log"] and "error" not in attempt)
    return row, attempt


def observe(home, apps, native, stack):
    """Hold the real invoker lock through the last sample and owner teardown."""
    if not apps:
        return lambda _: {}
    directory = home / ".local/state/gway-remote"
    from .attempts import receipt_path
    require(len(set(apps)) == len(apps) and set(apps) <= COMPONENTS.keys()
            and all("publisher:" + app in native for app in apps))
    streams = {}
    for app in sorted(apps):
        lock = receipt_path(directory, COMPONENTS[app]).with_suffix(".lock")
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        identity(lock, stream, "READ")
        streams[app] = stream

    def sample(releases):
        return {app: inspect(directory, app, releases["publisher:" + app][0], streams[app])
                for app in apps}

    return sample
