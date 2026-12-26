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
import re
import secrets
import stat
import time

from . import mcp_deployment_broker as broker
from .mcp_deployment_resolver import deployment_catalog
from .mcp_installed_providers import discover_installed_providers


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
    return locks


def _named(path, identity, directory=False):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == os.geteuid()
            and (info.st_dev, info.st_ino) == identity
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            and not info.st_mode & 0o077, "capture-identity")


@contextmanager
def reserve(auth, review, requirements, *, jobs, token, witness):
    """Borrow the Jobs freeze. Keep locks through caller teardown, never thaw.

    The trusted inventory witness runs under exclusion and returns the exact
    writer footprint and outstanding incompatible effects, including queued
    transitions and incomplete publications. Missing observation is fatal.
    """
    locks = _plan(auth, review, requirements)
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
        for path, identity in [(publication, auth.publication_id), *sorted(locks.items())]:
            require(identity not in held, "capture-lock-alias")
            _named(path, identity)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held[identity] = path, fd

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
            for (dev, ino), (path, fd) in held.items():
                _named(path, (dev, ino))
                info = os.fstat(fd)
                device = f"{os.major(dev):02x}:{os.minor(dev):02x}:{ino}"
                expected = ["FLOCK", "ADVISORY", "WRITE", str(pid), device, "0", "EOF"]
                require((info.st_dev, info.st_ino) == (dev, ino) and any(
                    line.startswith("lock:") and line.split()[2:] == expected
                    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()),
                    "capture-lock-lost")
            bound()
            try:
                (state / broker.PENDING).lstat()
            except FileNotFoundError:
                return
            raise ValueError("publication-pending")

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
