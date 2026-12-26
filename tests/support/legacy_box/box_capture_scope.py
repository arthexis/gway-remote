"""Unregistered capture boundary. No RPC, admission decision or receipt edits.

Only the authenticated local supervisor supplies Authority, Jobs and the
independent owner witness. Never construct them from request parameters.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import time

from gway_remote import mcp_deployment_broker as broker
from gway_remote.mcp_deployment_resolver import deployment_catalog
from gway_remote.mcp_installed_providers import discover_installed_providers


@dataclass(frozen=True)
class Writer:
    operation: str
    resource: str
    kind: str
    # Reviewed existing owner lock. One inode may protect several operations.
    lock: Path | None
    identity: tuple | None


@dataclass(frozen=True)
class Authority:
    node: str
    uid: int
    boot: str
    registry_sha256: str
    policy_sha256: str
    requirements_sha256: str
    ledger: Path
    ledger_id: tuple
    broker_id: tuple
    publication_id: tuple
    writers: tuple
    deadline_ns: int


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)
    return hashlib.sha256((raw + "\n").encode("ascii")).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _plan(auth, review, requirements):
    require(type(auth) is Authority and type(auth.writers) is tuple
            and 0 < len(auth.writers) <= 4096
            and review["mode"] in ("manual", "scheduled")
            and auth.node == review["box_id"]
            and re.fullmatch("[0-9a-f]{64}", auth.policy_sha256)
            and review["policy_sha256"] == auth.policy_sha256
            and requirements["review_sha256"] == digest(review)
            and digest(requirements) == auth.requirements_sha256
            and requirements["backup_admitted"] is False, "capture-binding")
    groups = requirements["groups"]
    require(groups and requirements["base"]["strategy"] == "local-system-v1"
            and "package-and-publication-exclusion" in requirements["base"]["required"],
            "unsupported-base")
    resources = {"@base"}
    online = set()
    for group in groups.values():
        members = group["members"]
        require(members and not resources.intersection(members)
                and set(group["requires"]) <= groups.keys(), "capture-group")
        resources.update(members)
        for name, row in members.items():
            if (row["method"] == "sqlite" and row["proof"] == "native-backup-restore"
                    and len(members) == 1 and not group["requires"] and not group["system_review"]):
                online.add(name)
    # A dependent group can need the same consistency point.
    for group in groups.values():
        for dependency in group["requires"]:
            online.difference_update(groups[dependency]["members"])
    locks, operations, protected = {}, set(), set()
    for writer in auth.writers:
        require(type(writer) is Writer and writer.resource in resources
                and writer.operation and writer.operation not in operations, "writer-inventory")
        operations.add(writer.operation)
        if writer.kind == "read" or (writer.kind == "sqlite-dml" and writer.resource in online):
            require(writer.lock is None and writer.identity is None, "compatible-contract")
            continue
        require(writer.kind in {"publish", "schema", "sqlite-dml", "mutate"}
                and writer.lock is not None and writer.identity is not None
                and locks.setdefault(writer.lock, writer.identity) == writer.identity,
                "unknown-conflict")
        if writer.resource != "@base" or writer.kind == "publish":
            protected.add(writer.resource)
    require(protected == resources, "uncovered-resource")
    # The installed AgentOps report timer is an independent systemd entry.
    # The selected durable agent state includes the outbox and delivery cursor.
    # reporting.flush takes this exact gate before the first local transition
    # and defers on contention. It does not take the deployment lock.
    if any(group["members"].get("agent-state", {}).get("owner") == "gway-agent-ops"
           for group in groups.values()):
        root = Path(pwd.getpwuid(auth.uid).pw_dir) / ".local/share/gway-agent-ops/dispatch"
        for gate in (root / "report.lock", root / "requests/submission.lock"):
            require(any(w.lock == gate and w.kind == "mutate"
                        and w.resource in ("@base", "agent-state") for w in auth.writers),
                    "agent-writer-gate-unbound")
        # The actual fds, inode identities and kernel ownership are checked
        # in reserve(), including before and after every effects challenge.
    return locks


def _named(path, identity, directory=False):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
            and (info.st_dev, info.st_ino) == identity
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            and not info.st_mode & 0o077, "capture-identity")


# Source-owned paths used by the actual installers. An authority must pin
# the corresponding existing inode separately, even without MCP publication.
NATIVE = {
    "publisher:repo": ".local/share/gway-repo/.deploy.lock",
    "publisher:agentops": ".local/share/gway-agent-ops/.deploy.lock",
    "publisher:lcd_sound": ".local/state/gway-lcd-sound/deploy.lock",
}


def _native(auth):
    rows = {w.operation: w for w in auth.writers if w.operation in NATIVE}
    if not rows:
        return None
    home = Path(pwd.getpwuid(auth.uid).pw_dir)
    require(home == Path.home() and home.resolve(strict=True) == home, "capture-home")
    for operation, writer in rows.items():
        require(writer.kind == "publish" and writer.resource == "@base"
                and writer.lock == home / NATIVE[operation], "wrong-native-lock")
    return home


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise ValueError("publication-pending")


def _pending_units(path, uid, prefix=""):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == uid and not info.st_mode & 0o022, "manager-identity")
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith(prefix):
                require(not entry.name.endswith(".pending"), "manager-effect-pending")


def _native_pending(auth, home):
    if home is None:
        return
    require(_native(auth) == home, "capture-home-changed")
    share = home / ".local/share"
    if any(w.operation == "appliance:agentops" for w in auth.writers):
        # workspace_access.writer admits and retires under this exact gate.
        # Check the original intent files, NOT active() which hides orphans.
        # This is additional protection, never settlement for detached work.
        root = share / "gway-agent-ops/dispatch"
        gate = root / "requests/submission.lock"
        require(any(w.lock == gate and w.resource == "@base" and w.kind == "mutate"
                    for w in auth.writers), "workspace-gate-unbound")
        _pending_units(gate.parent / "unit-effects", auth.uid)
        for path in (root, gate.parent, root / "workspace-writers",
                     root / "repository-leases", root / "distributed-leases", root / "reservation-adapter"):
            try:
                info = path.lstat()
            except FileNotFoundError:
                require(path not in (root, gate.parent, root / "workspace-writers"),
                        "workspace-state-unavailable")
                continue
            require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
                    and info.st_uid == auth.uid and not info.st_mode & 0o077, "workspace-identity")
            if path not in (root, gate.parent):
                with os.scandir(path) as items:
                    require(next(items, None) is None, "workspace-effect-pending")
    for writer in auth.writers:
        if writer.operation == "publisher:repo":
            _absent(writer.lock.parent / ".deploy.pending")
        elif writer.operation == "publisher:lcd_sound":
            root = share / "gway-lcd-sound"
            require(root.resolve(strict=True) == root and root.is_dir()
                    and root.stat().st_uid == auth.uid and not root.stat().st_mode & 0o022,
                    "lcd-publication-root")
            _pending_units(root, auth.uid, ".renderer-")
            for name in ("activation.pending.json", "renderer-restart.pending", "prune.pending.json"):
                _absent(root / name)
        elif writer.operation == "publisher:agentops":
            root = writer.lock.parent
            for index, item in enumerate(root.iterdir()):
                require(index < 4096 and not item.name.startswith(".release-effect-pending-"),
                        "publication-pending")
            releases = root / "releases"
            require(releases.resolve(strict=True) == releases and releases.is_dir()
                    and releases.stat().st_uid == auth.uid and not releases.stat().st_mode & 0o022,
                    "agentops-release-root")
            for index, release in enumerate(releases.iterdir()):
                require(index < 4096 and re.fullmatch("[0-9a-f]{40}", release.name)
                        and stat.S_ISDIR(release.lstat().st_mode), "unknown-agentops-release")
                _absent(release / ".agentops-build-pending")


@contextmanager
def reserve(auth, review, requirements, *, jobs, token, witness, operator_fd=None):
    """Borrow the Jobs freeze. Keep locks through caller teardown, never thaw.

    The trusted inventory witness runs under exclusion and returns the exact
    writer footprint and outstanding incompatible effects, including queued
    transitions and incomplete publications. Missing observation is fatal.
    """
    locks = _plan(auth, review, requirements)
    home = _native(auth)
    state = broker.STATE_DIR
    publication = state / broker.LOCK_NAME
    pid = os.getpid()
    live = True

    def bound():
        require(live and os.getpid() == pid and os.geteuid() == auth.uid
                and os.uname().nodename.split(".")[0] == auth.node
                and Path("/proc/sys/kernel/random/boot_id").read_text().strip() == auth.boot
                and Path(jobs.path) == auth.ledger and time.monotonic_ns() < auth.deadline_ns,
                "capture-expired")
        _named(state, auth.broker_id, True)
        _named(auth.ledger, auth.ledger_id)
        require(jobs.maintenance_gate_idle(token) is True, "capture-gate")

    with ExitStack() as stack:
        bound()
        transition = stack.enter_context(broker._transition_scope(state, exclusive=True))
        held = {}
        operator = next((w for w in auth.writers if w.operation == "operator-deployment"), None)
        if operator_fd is not None:
            require(type(operator_fd) is int and operator_fd >= 3 and operator is not None
                    and operator.resource == "@base" and operator.kind == "publish"
                    and operator.lock == Path(pwd.getpwuid(auth.uid).pw_dir) /
                    ".local/state/gway-remote/deploy.lock", "operator-binding")
        for path, identity in [(publication, auth.publication_id), *sorted(locks.items())]:
            require(identity not in held, "capture-lock-alias")
            _named(path, identity)
            if operator_fd is not None and path == operator.lock:
                # A second open would conflict with Box itself. Never duplicate,
                # unlock or close its descriptor. The kernel FLOCK, owner PID,
                # path and inode are verified before any observation and on exit.
                held[identity] = path, operator_fd, "WRITE"
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            # LCD nested installers treat an ancestor WRITE flock as permission.
            # A shared observer blocks writers without granting that authority.
            shared = home is not None and path == home / NATIVE["publisher:lcd_sound"]
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            held[identity] = path, fd, "READ" if shared else "WRITE"

        def guard():
            bound()
            transition()
            sources = tuple(discover_installed_providers())
            catalog = deployment_catalog(discover=lambda: sources)
            publishers = {w.operation for w in auth.writers
                          if w.resource == "@base" and w.kind == "publish"}
            require(catalog and all(row["status"] in ("declared", "no_declaration")
                                    and "publisher:" + row["application"] in publishers
                                    for row in catalog), "unmapped-provider")
            current = digest([asdict(source) for source in sorted(sources, key=lambda s: s.source_id)])
            require(current == auth.registry_sha256, "registry-changed")
            for (dev, ino), (path, fd, mode) in held.items():
                _named(path, (dev, ino))
                info = os.fstat(fd)
                device = f"{os.major(dev):02x}:{os.minor(dev):02x}:{ino}"
                expected = ["FLOCK", "ADVISORY", mode, str(pid), device, "0", "EOF"]
                require((info.st_dev, info.st_ino) == (dev, ino) and any(
                    line.startswith("lock:") and line.split()[2:] == expected
                    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()),
                    "capture-lock-lost")
            bound()
            _absent(state / broker.PENDING)
            _native_pending(auth, home)

        def check():
            nonlocal live
            try:
                guard()
                challenge = secrets.token_hex(32)
                response = witness(challenge)
                require(type(response) is tuple and response == (
                    challenge, auth.requirements_sha256, auth.writers, ()), "current-effects-unknown")
                require(_plan(auth, review, requirements) == locks, "scope-changed")
                guard()
            except BaseException:
                live = False
                raise

        try:
            check()
            yield check
            check()
        finally:
            live = False
