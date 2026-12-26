"""Bounded synchronous release observations for the owner side of a rehearsal.

Never execute provider code or follow a registration to choose code. The
root side independently reads the administrative publication at each sample.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import box_capture_scope as scope

SHA = re.compile("[a-f0-9]{40}")
PENDING = ".release-effect-pending-"


def require(ok):
    scope.require(ok, "release-unverified")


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


def link(path, expected):
    info = path.lstat()
    require(stat.S_ISLNK(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and path.resolve(strict=True) == expected)
    return stamp(info), os.readlink(path)


def agentops(home, root, current, deployment, identity):
    require(not any(item.startswith((PENDING, ".build-", ".verified-", ".reconcile-history-",
                                     ".agent-release-")) for item in names(root)))
    evidence = file(root / ".release-effect-returned")
    row = json.loads(evidence)
    require(json.dumps(row, sort_keys=True, separators=(",", ":")).encode() == evidence
            and set(row) == {"schema", "operation", "targets", "nonce", "boot", "lock"}
            and row["schema"] == 1 and row["lock"] == list(identity)
            and re.fullmatch("[a-f0-9]{32}", row["nonce"])
            and re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", row["boot"]))
    operation, targets = row["operation"], row["targets"]
    require(type(targets) is list and targets and all(SHA.fullmatch(t) for t in targets))
    releases = root / "releases"
    previous = (root / "previous").resolve(strict=True)
    require(previous.parent == releases and SHA.fullmatch(previous.name) and previous.name != current)
    history = json.loads(file(root / "verified-releases.json"))
    require(history["schema"] == 1 and 0 < len(history["verified"]) <= 32)
    verified = {r["sha"]: r["identity"] for r in history["verified"]}
    require(len(verified) == len(history["verified"]))
    active = releases / current
    links = (link(root / "current", active), link(root / "previous", previous),
             link(home / ".local/bin/agent", active / "bin/agent"))
    inventory = []
    for name in names(releases):
        require(SHA.fullmatch(name))
        path = releases / name
        info = directory(path)
        scope._absent(path / ".agentops-build-pending")
        marker = path / ".agentops-build-complete"
        try:
            marker.lstat()
        except FileNotFoundError:
            require(verified.get(name) == list(info[:2]))
        else:
            require(file(marker) == f"v1 {name} {info[0]} {info[1]}\n".encode())
        inventory.append((name, info, file(path / "bin/agent", True)))
    for name in (current, previous.name):
        require(verified.get(name) == list(directory(releases / name)[:2]))
    if operation == "prune":
        for name in targets:
            scope._absent(releases / name)
    else:
        require((operation, targets) in (("install", [current]), ("publish", [current, deployment]),
                                        ("reconcile", [current, previous.name])))
    return row, inventory, links, file(active / "bin/agent-mcp", True)


def lcd_mcp(root, revision, entry):
    # Match release_preflight.verify_mcp_digest. Local activation/renderer
    # effects are separate from this MCP-only payload.
    releases = root / "mcp-releases"
    target = releases / revision
    require(all(SHA.fullmatch(name) for name in names(releases)))
    require(entry == target / "scripts/gway/lcd-sound-mcp")
    before = directory(target)
    files = {}
    total = count = 0

    def failed(exc):
        raise exc

    for base, dirs, leaves in os.walk(target, onerror=failed, followlinks=False):
        count += len(dirs) + len(leaves)
        require(count <= 4096)
        path = Path(base)
        directory(path)
        for name in dirs:
            item = path / name
            relative = item.relative_to(target).as_posix()
            require(name != "__pycache__" and
                    (relative in ("scripts", "scripts/gway") or relative.startswith("scripts/gway/")))
            directory(item)
        for name in leaves:
            item = path / name
            relative = item.relative_to(target).as_posix()
            require(relative == ".mcp-release-digest" or
                    (relative.startswith("scripts/gway/") and not name.endswith((".pyc", ".pyo", ".pyd"))))
            info = item.lstat()
            total += info.st_size
            require(total <= 32*1024*1024 and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_uid == os.geteuid() and not info.st_mode & 0o022)
            fd = os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                require(stamp(os.fstat(fd)) == stamp(info))
                data = stream.read(info.st_size+1)
                require(len(data) == info.st_size and stamp(item.lstat()) == stamp(info))
            files[relative] = data
    for name in ("lcd-sound-mcp", "lcd_sound_mcp.py", "gway-lcd-sound", "lcd_control.py", "sound.sh"):
        require("scripts/gway/" + name in files)
    for name in ("lcd-sound-mcp", "gway-lcd-sound"):
        file(target / "scripts/gway" / name, True)
    marker = files.pop(".mcp-release-digest")
    actual = hashlib.sha256()
    for name in sorted(files, key=Path):
        actual.update(name.encode() + b"\0" + len(files[name]).to_bytes(8, "big") + files[name])
    require(marker.strip() == actual.hexdigest().encode() and directory(target) == before)
    return before, actual.hexdigest()


def sequence(root, lock, pin):
    """Recompute the independently pinned continuous prefix while owner locks are held."""
    path = root / ".release-events-v1"
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4194304
            and [info.st_dev, info.st_ino] == pin["identity"])
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(stamp(os.fstat(fd)) == stamp(info))
        raw = stream.read(4194305)
        require(stamp(os.fstat(fd)) == stamp(path.lstat()) == stamp(info)
                and len(raw) == info.st_size and raw.endswith(b"\n")
                and hashlib.sha256(raw).hexdigest() == pin["tip"])
    require(raw.count(b"\n") == pin["events"] and 0 < pin["events"] <= 8192
            and pin["events"] % 2 == 0)
    digest = hashlib.sha256()
    pending = None
    for number, line in enumerate(raw.splitlines(keepends=True), 1):
        event = json.loads(line)
        require(json.dumps(event, separators=(",", ":"), sort_keys=True).encode()+b"\n" == line
                and set(event) == {"generation", "seq", "operation", "targets", "node", "uid",
                                   "resource", "lock", "boot", "previous", "kind"}
                and event["generation"] == pin["generation"]
                and type(event["seq"]) is int and event.pop("seq") == number
                and event.pop("previous") == digest.hexdigest()
                and event["uid"] == os.geteuid() and event["node"] == os.uname().nodename
                and event["lock"] == list(lock) and event["resource"] == root.name
                and re.fullmatch("[a-f0-9-]{36}", event["boot"])
                and event["operation"] in (("stage", "publish", "prune") if root.name == "gway-repo"
                                           else ("install", "reconcile", "publish", "prune")))
        kind = event.pop("kind")
        if number % 2:
            require(kind == "intent")
            pending = event
        else:
            require(kind == "returned" and pending == event)
            pending = None
        digest.update(line)
    require(pending is None and digest.hexdigest() == pin["tip"])
    return digest.hexdigest()


def observe(auth, selected):
    """Called only inside reserve's checked flock scope, never an authority."""
    if not selected:
        return {}
    home = scope._native(auth)
    require(home is not None)
    registry = {s.source_id: s for s in scope.discover_installed_providers()}
    result = {}
    for operation in sorted(selected):
        require(operation in scope.NATIVE)
        writer = next(w for w in auth.writers if w.operation == operation)
        root = writer.lock.parent
        app = operation.split(":")[1]
        registration = registry[app]
        current = registration.revision
        require(SHA.fullmatch(current))
        if app == "lcd_sound":
            root = home / ".local/share/gway-lcd-sound"
        before = directory(root)
        if app == "agentops":
            require(Path(registration.executable) == root / "current/bin/agent-mcp")
            payload = agentops(home, root, current, (registration.deployment or {}).get("revision"),
                               writer.identity)
        elif app == "lcd_sound":
            payload = lcd_mcp(root, current, Path(registration.executable))
        else:
            scope._absent(root / ".deploy.pending")
            releases = root / "releases"
            require(Path(registration.executable) == releases / current / "bin/gway-repo-mcp")
            listing = names(releases)
            require(current in listing and all(SHA.fullmatch(name) for name in listing))
            payload = [(name, directory(releases / name),
                        file(releases / name / "bin/gway-repo-mcp", True)) for name in listing]
        require(before == directory(root))
        result[operation] = [current, scope.digest([before, writer.identity, payload])]
    return result
