"""Best-effort, owner-local deployment observation for display consumers.

Do not run probes here. A real deep status report is the sole input.
"""
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile

SCHEMA = "gway-remote/local-status-snapshot/v1"
NAME = "gway-remote-local-status.json"
INSTALLATION = frozenset(("activated", "staged", "unavailable", "unknown"))
RUNTIME = frozenset(("healthy", "unhealthy", "not_applicable", "unknown"))
MAX_BYTES = 32768


def _instant(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("naive observation timestamp")
    return parsed


def project(report):
    if report.get("schema") != "gway-remote/status/v1" or report.get("depth") != "deep":
        raise ValueError("deep observation required")
    node = report["node"].split(".", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", node):
        raise ValueError("invalid node")
    _instant(report["checked_at"])
    components = report["components"]
    if not isinstance(components, list) or not 1 <= len(components) <= 64:
        raise ValueError("invalid components")
    rows = []
    names = set()
    for component in components:
        name = component["name"]
        evidence = component["deployment_evidence"]
        if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
                or name in names or evidence.get("schema_version") != 1
                or evidence.get("installation_state") not in INSTALLATION
                or evidence.get("runtime_state") not in RUNTIME):
            raise ValueError("invalid component evidence")
        names.add(name)
        rows.append({"name": name, "installation_state": evidence["installation_state"],
                     "runtime_state": evidence["runtime_state"]})
    return {"schema": SCHEMA, "node": node, "observed_at": report["checked_at"],
            "components": rows}


def runtime_directory():
    # Do not use HOME or accept arbitrary XDG_RUNTIME_DIR (may be persistent).
    path = Path("/run/user") / str(os.getuid())
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("private user runtime required")
    mount = None
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        target = before.split()[4]
        if str(path) == target or str(path).startswith(target.rstrip("/") + "/"):
            if mount is None or len(target) >= len(mount[0]):
                mount = (target, after.split()[0])
    if mount is None or mount[1] != "tmpfs":
        raise ValueError("volatile runtime required")
    return path


def _write_projection(path, snapshot):
    raw = (json.dumps(snapshot, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("snapshot exceeds bound")
    lock = path.with_suffix(".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe snapshot lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            oldfd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            oldfd = None
        if oldfd is not None:
            with os.fdopen(oldfd, "rb") as old:
                info = os.fstat(old.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("unsafe snapshot")
                try:
                    previous = json.loads(old.read(MAX_BYTES + 1))
                    if (previous.get("schema") == snapshot["schema"] and previous.get("node") == snapshot["node"]
                            and _instant(previous["observed_at"]) > _instant(snapshot["observed_at"])):
                        return False
                except (AttributeError, KeyError, TypeError, ValueError):
                    pass
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name, delete=False) as output:
                temp = Path(output.name)
                output.write(raw)
            os.replace(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return True
    finally:
        os.close(fd)


def publish(report):
    """A missing runtime or failed publication must never fail status."""
    try:
        return _write_projection(runtime_directory() / NAME, project(report))
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return False
