"""Unregistered Odoo maintenance observations. Never an admission decision.

Only independently reviewed, local owner code may provide pins, held descriptors
and ledgers. No tool argument, provider output or broker history is a witness.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import time

from . import mcp_deployment_broker as broker
from .mcp_installed_providers import discover_installed_providers
from .mcp_source_policy import load_source_policy


LOCAL = frozenset({
    "publish", "ansible", "prune", "gateway", "helper", "cli", "jobs",
    "units", "receipts", "artifacts", "retry", "remote_effects", "credentials",
})
NATIVE = frozenset({"database", "filestore", "migration"})


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _one(entries):
    matches = [item for item in entries if item.source_id == "odoo"]
    require(len(matches) == 1 and matches[0].enabled is True, "odoo-registration")
    return matches[0]


def _stamp(info):
    # Reading an executable can advance atime, even on a relatime mount.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_uid,
            info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _file(name):
    path = broker._trusted(name, executable=True)
    before = path.lstat()
    require(before.st_nlink == 1 and before.st_size <= 8 * 1024 * 1024, "odoo-file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        require(_stamp(before) == _stamp(os.fstat(stream.fileno())), "odoo-replaced")
        data = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
        require(len(data) == before.st_size and _stamp(before) == _stamp(after) == _stamp(path.lstat()), "odoo-file-changed")
    return hashlib.sha256(data).hexdigest()


def configured_binding(policy_path, policy_sha256):
    """Fingerprint both configured routes and the declared runner, without execution.

    This is NOT evidence of the route loaded by an already running service.
    """
    installed = _one(discover_installed_providers())
    sources, _ = load_source_policy(policy_path, expected_sha256=policy_sha256)
    gateway = _one(sources)
    require(installed.deployment is not None, "odoo-runner-missing")
    runner = broker._eligible("odoo", resolve=lambda _: installed.deployment)
    return broker._declaration_digest({
        "policy": policy_sha256,
        "installed": asdict(installed), "gateway": asdict(gateway),
        "installed_bytes": _file(installed.executable),
        "gateway_bytes": _file(gateway.executable),
        "runner_bytes": _file(runner["runner"]),
    })


@dataclass(frozen=True)
class HelperPin:
    selection: str
    configured: str
    effective: str
    inventory: str
    writers: frozenset
    lock_ids: frozenset


@dataclass(frozen=True)
class Inventory:
    selection: str
    effective: str
    inventory: str
    writers: frozenset
    remote_upstream: bool
    local_database: bool
    local_filestore: bool
    active_or_pending: bool
    complete: bool


def _lock(path, fd, original):
    """Inspect a borrowed, continuously held descriptor. Never acquire or release it."""
    info = os.fstat(fd)
    require(path.is_absolute() and path.resolve(strict=True) == path
            and stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and not info.st_mode & 0o077
            and _stamp(path.lstat()) == _stamp(original) == _stamp(info),
            "odoo-lock-changed")
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        parts = line.split()
        if (len(parts) == 9 and parts[0] == "lock:" and parts[7:] == ["0", "EOF"]
                and parts[2:6] == ["FLOCK", "ADVISORY", "WRITE", str(os.getpid())]):
            major, minor, inode = parts[6].split(":")
            if (os.makedev(int(major, 16), int(minor, 16)), int(inode)) == (info.st_dev, info.st_ino):
                return info.st_dev, info.st_ino
    raise ValueError("odoo-exclusion-lost")


def index_digest(index):
    require(type(index) is tuple and len(index) <= 4096, "odoo-ledger-unknown")
    require(all(type(row) is tuple and len(row) == 4 and all(map(digest, row))
                for row in index), "odoo-ledger-invalid")
    require(len({row[:3] for row in index}) == len(index), "odoo-effect-duplicate")
    return broker._declaration_digest(sorted(index))


def reconcile(expected, settled):
    """Join independent effect and final-receipt indexes, never infer a result.

    Keys are request, attempt and target/payload binding digests. Values bind
    the independently expected final evidence to the observed receipt digest.
    """
    expected_digest = index_digest(expected)
    require(expected_digest == index_digest(settled) and set(expected) == set(settled),
            "odoo-effect-unreconciled")
    return expected_digest


@contextmanager
def observe_helper(pin, *, locks, configured, inventory, effects, receipts, deadline_ns):
    """Cross-check trusted owner observations inside an existing supervisor hold.

    Callbacks are independent in-process readers, never supplied by a request.
    The supervisor owns continuous fencing, boot and process identity, native
    receipt authentication, cancellation and the outer watchdog.
    """
    require(type(pin) is HelperPin and all(map(digest, (
        pin.selection, pin.configured, pin.effective, pin.inventory)))
        and type(pin.writers) is frozenset and LOCAL <= pin.writers
        and not NATIVE.intersection(pin.writers)
        and all(type(w) is str and w.strip() for w in pin.writers), "odoo-plan")
    require(type(deadline_ns) is int and 0 < deadline_ns - time.monotonic_ns() <= 30_000_000_000,
            "odoo-deadline")
    require(type(locks) is dict, "odoo-lock-map")
    held = dict(locks)
    require(held.keys() == pin.writers, "odoo-writers")
    pid = os.getpid()
    live = True

    def guard():
        require(live and pid == os.getpid() and time.monotonic_ns() < deadline_ns, "odoo-expired")
        identities = frozenset((role, *_lock(*binding)) for role, binding in held.items())
        require(type(pin.lock_ids) is frozenset and identities == pin.lock_ids
                and len({row[1:] for row in identities}) > 1, "odoo-lock-coverage")

    def read(reader):
        guard()
        challenge = secrets.token_hex(32)
        echo, value = reader(challenge)
        guard()
        require(type(echo) is str and echo == challenge, "odoo-stale")
        return value

    def sample():
        nonlocal live
        try:
            guard()
            require(configured() == pin.configured, "odoo-registration-changed")
            before = read(inventory)
            require(type(before) is Inventory and before.selection == pin.selection
                    and before.effective == pin.effective and before.inventory == pin.inventory
                    and type(before.writers) is frozenset and before.writers == pin.writers
                    and before.remote_upstream is True and before.local_database is False
                    and before.local_filestore is False and before.active_or_pending is False
                    and before.complete is True, "odoo-scope")
            expected = read(effects)
            result = reconcile(expected, read(receipts))
            require(read(effects) == expected and read(inventory) == before
                    and configured() == pin.configured, "odoo-inventory-changed")
            guard()
            return result
        except BaseException:
            live = False
            raise

    baseline = sample()

    def recheck():
        nonlocal live
        if sample() != baseline:
            live = False
            raise ValueError("odoo-ledger-changed")
        return {"backup_admitted": False, "external_coverage": "unverified"}

    try:
        yield recheck
        recheck()
    finally:
        live = False
