"""Read-only quality pilot observation outside the appliance rollout targets."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess

SERVICE = "gway-remote-rust-pilot"
EVIDENCE = Path("/etc") / SERVICE / "active.json"
BROKER_SOCKET = Path("/run") / SERVICE / "requests.sock"
UNITS = (f"{SERVICE}.service", f"{SERVICE}-ssh.service")
FILES = {
    f"usr/libexec/{SERVICE}": Path(f"/usr/libexec/{SERVICE}"),
    **{f"usr/lib/systemd/system/{unit}": Path("/etc/systemd/system") / unit for unit in UNITS},
}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _read(path, maximum):
    for parent in path.parents:
        meta = parent.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
            raise ValueError("unsafe pilot directory")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022
                or meta.st_nlink != 1 or meta.st_size > maximum):
            raise ValueError("unsafe pilot file")
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("oversized pilot file")
    return data


def _sample(unit):
    raw = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--property=Id,LoadState,ActiveState,SubState,MainPID,InvocationID", unit],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, text=True, timeout=4,
        stderr=subprocess.DEVNULL,
    )
    fields = dict(line.split("=", 1) for line in raw.splitlines())
    pid = fields.get("MainPID", "")
    invocation = fields.get("InvocationID", "")
    if (fields.get("Id") != unit or fields.get("LoadState") != "loaded"
            or fields.get("ActiveState") != "active" or fields.get("SubState") != "running"
            or not re.fullmatch(r"[1-9][0-9]*", pid) or not re.fullmatch(r"[0-9a-f]{32}", invocation)):
        return None
    return {"pid": int(pid), "invocation": invocation}


def _listener_ready(endpoint):
    if (type(endpoint) is not dict or set(endpoint) != {"address", "port"}
            or type(endpoint["port"]) is not int or not 1024 <= endpoint["port"] <= 65535
            or ipaddress.IPv4Address(endpoint["address"]) not in ipaddress.IPv4Network("10.0.0.0/8")):
        return False
    try:
        with socket.create_connection((endpoint["address"], endpoint["port"]), timeout=0.25) as peer:
            with peer.makefile("rb") as stream:
                return stream.readline(256).startswith(b"SSH-2.0-")
    except OSError:
        return False


def _broker_socket_ready():
    for parent in BROKER_SOCKET.parents:
        meta = parent.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
            return False
    meta = BROKER_SOCKET.lstat()
    return stat.S_ISSOCK(meta.st_mode) and meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o660


def observe():
    """Installed bytes and unchanged service invocation must agree."""
    if socket.gethostname() != "gway-004":
        return None, None
    try:
        raw = _read(EVIDENCE, 8192)
        expected = json.loads(raw)
        if (type(expected) is not dict or set(expected) != {"revision", "files", "units", "listener"}
                or not _SHA.fullmatch(expected["revision"])
                or type(expected["files"]) is not dict or set(expected["files"]) != set(FILES)
                or type(expected["units"]) is not dict or set(expected["units"]) != set(UNITS)):
            return None, None
        before = {unit: _sample(unit) for unit in UNITS}
        for name, path in FILES.items():
            if (not _DIGEST.fullmatch(expected["files"][name])
                    or hashlib.sha256(_read(path, 16 * 1024 * 1024)).hexdigest() != expected["files"][name]):
                return None, None
        listening = _broker_socket_ready() and _listener_ready(expected["listener"])
        after = {unit: _sample(unit) for unit in UNITS}
        if raw != _read(EVIDENCE, 8192):
            return None, None
        healthy = listening and all(before.values()) and before == after == expected["units"]
        return expected["revision"], healthy
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return None, None
