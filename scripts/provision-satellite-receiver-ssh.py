#!/usr/bin/python3 -I
"""Install an explicitly approved existing public key, receiver-only on one satellite."""
import base64
import hashlib
import os
from pathlib import Path
import pwd
import socket
import stat
import sys
import tempfile

NODES = {"gway-002", "gway-005"}
DEST = Path("/usr/local/libexec")
STAGE = Path("/var/lib/gway-receiver-ssh-stage")
FILES = ("satellite-receiver-ssh-dispatch.py", "satellite-runtime-profile-root.sh")
FORCED = 'from="10.90.0.1",restrict,command="/usr/local/libexec/gway-satellite-receiver-ssh-dispatch.py"'
MAX = 65536


def check_dir(path, uid):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        raise PermissionError(f"untrusted directory: {path}")


def read(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > MAX):
            raise PermissionError(f"untrusted file: {path}")
        data = stream.read(MAX + 1)
        if len(data) > MAX:
            raise PermissionError("input too large")
        return data


def optional_read(path, uid):
    try:
        return read(path, uid)
    except FileNotFoundError:
        return None


def publish(path, data, previous, uid, gid, mode):
    if optional_read(path, uid) != previous:
        raise PermissionError(f"concurrent change: {path}")
    fd, tmp = tempfile.mkstemp(prefix=".gway-receiver-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        if optional_read(path, uid) != previous:
            raise PermissionError(f"concurrent change: {path}")
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def binding(blob, fingerprint):
    raw = base64.b64decode(blob, validate=True)
    prefix = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
    if len(raw) != len(prefix) + 32 or not raw.startswith(prefix):
        raise ValueError("expected one Ed25519 public key")
    canonical = base64.b64encode(raw).decode()
    actual = "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    if canonical != blob or actual != fingerprint:
        raise ValueError("public key/fingerprint mismatch")
    return f"{FORCED} ssh-ed25519 {blob} gway-001-receiver-maintenance-1121".encode()


def updated_keys(first, second, blob, line):
    first = first or b""
    second = second or b""
    # A duplicate, differently restricted or unrestricted route is not safe.
    token = blob.encode()
    matches = [entry for entry in first.splitlines() if token in entry.split()]
    if any(token in entry.split() for entry in second.splitlines()):
        raise PermissionError("key is already present in authorized_keys2")
    if matches:
        if matches != [line]:
            raise PermissionError("key has a different or duplicate authorization")
        return first
    return first + (b"\n" if first and not first.endswith(b"\n") else b"") + line + b"\n"


def main(node, blob, fingerprint):
    if os.geteuid() != 0 or node not in NODES or socket.gethostname().split(".", 1)[0] != node:
        raise PermissionError("root on explicitly approved satellite required")
    line = binding(blob, fingerprint)
    owner = pwd.getpwnam("arthe")  # Existing pinned owner SSH account, not the executor.
    if owner.pw_uid == 0 or owner.pw_dir != "/home/arthe":
        raise PermissionError("unexpected owner account")
    home = Path(owner.pw_dir)
    for directory in home.parents:
        check_dir(directory, 0)
    check_dir(home, owner.pw_uid)
    ssh = home / ".ssh"
    if not ssh.exists():
        ssh.mkdir(mode=0o700)
        os.chown(ssh, owner.pw_uid, owner.pw_gid)
    check_dir(ssh, owner.pw_uid)
    keyfile = ssh / "authorized_keys"
    old = optional_read(keyfile, owner.pw_uid)
    second = optional_read(ssh / "authorized_keys2", owner.pw_uid)
    new = updated_keys(old, second, blob, line)
    for directory in (*STAGE.parents, STAGE, *DEST.parents):
        check_dir(directory, 0)
    if not DEST.exists():
        DEST.mkdir(mode=0o755)
    check_dir(DEST, 0)
    # Publish only reviewed staged content, before adding the new authorization.
    for name in FILES:
        source = read(STAGE / name, 0)
        destination = DEST / ("gway-" + name)
        prior = optional_read(destination, 0)
        if prior is None:
            publish(destination, source, None, 0, 0, 0o755)
        elif prior != source or not destination.stat().st_mode & 0o111:
            raise PermissionError("different installed wrapper; explicit review required")
    if new != old:
        if optional_read(ssh / "authorized_keys2", owner.pw_uid) != second:
            raise PermissionError("concurrent authorized_keys2 change")
        publish(keyfile, new, old, owner.pw_uid, owner.pw_gid, 0o600)
    print(f"{node}: receiver-only authorization verified ({fingerprint})")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("usage: provision-satellite-receiver-ssh.py NODE PUBLIC_KEY_BLOB SHA256:FINGERPRINT")
    main(*sys.argv[1:])
