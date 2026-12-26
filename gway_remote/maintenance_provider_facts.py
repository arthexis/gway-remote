"""Local, unregistered facts for #1250. No admission or provider execution.

Pins, directory identities and held descriptors come only from an independent
owner supervisor. A reader cannot establish that the supervisor covered every
writer. Empty subtrees say nothing about detached work or durable effects.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import os
import stat
from pathlib import Path
import time

from .maintenance_odoo import _file, _lock, _stamp, broker, digest, require
from .mcp_installed_providers import INSTALL_DIR, discover_installed_providers
from .mcp_source_policy import load_source_policy

ROOT = Path("/sys/fs/cgroup")


@dataclass(frozen=True)
class Pin:
    # Hashes of the two registrations plus their measured code, independently
    # provisioned. None means the registration must be absent in that registry.
    installed: str | None
    gateway: str | None
    # Relative cgroup names with per-boot (device, inode) from the supervisor.
    subtrees: tuple
    active_link: tuple | None = None


def _launcher(entry, pins):
    pin = pins.get(entry.source_id) if pins else None
    if pin is None or pin.active_link is None:
        return _file(entry.executable)
    # Only measure the approved target through its canonical address. Never
    # follow a link to choose the file or use this observation for execution.
    root = Path.home() / ".local/share/gway-agent-ops"
    link = root / "current"
    target = root / "releases" / entry.revision
    require(entry.source_id == "agentops" and root.resolve(strict=True) == root
            and Path(entry.executable) == link / "bin/agent-mcp", "active-registration")
    def verify():
        named = link.lstat()
        require(stat.S_ISLNK(named.st_mode) and named.st_uid == os.geteuid()
                and named.st_nlink == 1 and _stamp(named) == pin.active_link
                and os.readlink(link) == str(target) and target.resolve(strict=True) == target,
                "active-link")
        for path in (root, target.parent, target, target / "bin"):
            broker._trusted(path, directory=True)
    verify()
    measured = _file(target / "bin/agent-mcp")
    verify()
    return measured


def _registrations(entries, pins=None):
    rows = {}
    for entry in entries:
        name = entry.source_id
        require(name not in rows and entry.enabled is True, "provider-registration")
        runner = None
        if entry.deployment is not None:
            target = broker._eligible(name, resolve=lambda _: entry.deployment)
            runner = _file(target["runner"])
        rows[name] = broker._declaration_digest({
            "registration": asdict(entry), "code": _launcher(entry, pins), "runner": runner,
        })
    return rows


def _publication(policy):
    """Reject generation drift even when a rename restores identical bytes."""
    root = Path(INSTALL_DIR)
    require(root.resolve(strict=True) == root and policy.resolve(strict=True) == policy,
            "provider-path")
    before = _stamp(root.lstat()), _stamp(policy.parent.lstat()), _stamp(policy.lstat())
    manifests = {}
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            require(index < 128, "provider-registry-size")
            if entry.name.endswith(".json"):
                require(entry.is_file(follow_symlinks=False), "provider-manifest")
                manifests[entry.name] = _stamp(entry.stat(follow_symlinks=False))
    return before, tuple(sorted(manifests.items()))


def _registry(path, checksum, pins):
    policy = Path(path)
    require(policy.resolve(strict=True) == policy and digest(checksum), "provider-policy")
    observed = _publication(policy)
    sources, _ = load_source_policy(path, expected_sha256=checksum)
    installed = _registrations(discover_installed_providers(), pins)
    gateway = _registrations(sources)
    require(installed.keys() | gateway.keys() == pins.keys(), "provider-set")
    for name, pin in pins.items():
        require((installed.get(name), gateway.get(name)) == (pin.installed, pin.gateway),
                "provider-identity")
    require(observed == _publication(policy), "provider-publication-race")
    return observed


def _host():
    namespaces = []
    for name in ("mnt", "pid", "cgroup", "user"):
        st = Path("/proc/self/ns", name).stat()
        require(os.path.samestat(st, Path("/proc/1/ns", name).stat()), "provider-namespace")
        namespaces.append((st.st_dev, st.st_ino))
    require(ROOT.resolve(strict=True) == ROOT, "provider-root")
    root = str(ROOT)
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        if fields[4] == root or fields[4].startswith(root + "/"):
            mounts.append((fields[0], fields[3], fields[4], fields[fields.index("-") + 1]))
    require(len(mounts) == 1 and mounts[0][1:] == ("/", root, "cgroup2"), "provider-mount")
    return (Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            tuple(namespaces), mounts[0][0])


def _empty(relative, device, inode):
    path = ROOT / relative
    require(type(relative) is str and relative and relative != "."
            and str(Path(relative)) == relative and not Path(relative).is_absolute()
            and ".." not in Path(relative).parts and path.resolve(strict=True) == path,
            "provider-subtree")
    flags = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_RDONLY
    directory = os.open(path, flags | os.O_DIRECTORY)
    try:
        info = os.fstat(directory)
        require(type(device) is int and type(inode) is int
                and info.st_dev == device == ROOT.stat().st_dev and info.st_ino == inode,
                "provider-cgroup-identity")
        fd = os.open("cgroup.events", flags | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as events:
            data = events.read(4097)
            require(len(data) <= 4096 and data.endswith(b"\n")
                    and os.fstat(fd).st_dev == device
                    and os.path.samestat(os.fstat(fd), (path / "cgroup.events").lstat()),
                    "provider-events")
        values = {}
        for line in data.splitlines():
            key, value = line.split()
            require(key not in values and value.isdigit(), "provider-format")
            values[key] = value
        require(values.get(b"populated") == b"0" and os.path.samestat(info, path.lstat())
                and path.resolve(strict=True) == path, "provider-populated-or-replaced")
    finally:
        os.close(directory)


@contextmanager
def observe(*, pins, host, policy_path, policy_sha256, held, deadline_ns):
    """Recheck all registries and kernel subtrees under borrowed owner locks.

    A separate external watchdog and continuous manager/publication fences
    are required. The local deadline cannot interrupt a blocked filesystem.
    """
    require(type(deadline_ns) is int and 0 < deadline_ns - time.monotonic_ns() <= 30_000_000_000,
            "provider-deadline")
    require(type(pins) is dict and type(held) is dict, "provider-plan")
    pins, held = dict(pins), dict(held)
    require(0 < len(pins) <= 48 and held.keys() == pins.keys() | {"@registry"},
            "provider-boundaries")
    trees = []
    for pin in pins.values():
        require(type(pin) is Pin and any(map(digest, (pin.installed, pin.gateway)))
                and all(v is None or digest(v) for v in (pin.installed, pin.gateway))
                and type(pin.subtrees) is tuple and pin.subtrees, "provider-pin")
        trees.extend(pin.subtrees)
    require(len(trees) <= 128 and all(type(row) is tuple and len(row) == 3 for row in trees)
            and len({(dev, ino) for _, dev, ino in trees}) == len(trees), "provider-subtrees")
    pid = os.getpid()
    live = True
    generation = None

    def guard():
        require(live and os.getpid() == pid and _host() == host, "provider-context")
        identities = {_lock(*binding) for binding in held.values()}
        require(len(identities) == len(held) and time.monotonic_ns() < deadline_ns,
                "provider-locks-or-timeout")

    def sample():
        nonlocal live, generation
        try:
            guard()
            observed = _registry(policy_path, policy_sha256, pins)
            if generation is None:
                generation = observed
            require(observed == generation, "provider-publication-changed")
            for tree in trees:
                require(time.monotonic_ns() < deadline_ns, "provider-timeout")
                _empty(*tree)
            require(_registry(policy_path, policy_sha256, pins) == generation,
                    "provider-publication-changed")
            guard()
            return {"registrations": len(pins), "empty_subtrees": len(trees),
                    "effects": "unverified", "backup_admitted": False}
        except BaseException:
            live = False
            raise

    try:
        sample()
        yield sample
        sample()
    finally:
        live = False
