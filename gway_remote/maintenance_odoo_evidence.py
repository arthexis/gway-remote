"""Offline supervisor for Odoo observations. No RPC, key provisioning or admission.

The owner supervisor must obtain each expected digest on an independent
authenticated channel. The challenge, envelope and hash alone prove no origin.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import secrets
import time

from .maintenance_fence_provenance import sample_local_boot, validate_claimed_binding
from .maintenance_odoo import (
    Inventory, _lock, broker, digest, index_digest, observe_helper, require,
)


@dataclass(frozen=True)
class Authority:
    node: str
    principal: str
    revision: str
    source: str
    request: str
    resources: tuple


def _clock():
    return sample_local_boot(
        read_boot=lambda: Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        monotonic_ns=time.monotonic_ns,
    )


@contextmanager
def _hold(pin, ordered):
    """Acquire pre-existing owner locks once in the externally reviewed order."""
    require(type(ordered) is tuple and ordered, "odoo-empty-plan")
    locks, seen = {}, set()
    with ExitStack() as stack:
        for path, original, roles in ordered:
            require(type(roles) is frozenset and roles and not roles.intersection(locks)
                    and roles <= pin.writers, "odoo-lock-roles")
            require(path.is_absolute() and path.resolve(strict=True) == path
                    and os.path.samestat(path.lstat(), original), "odoo-lock-path")
            fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            key = _lock(path, fd, original)
            require(key not in seen, "odoo-lock-alias")
            seen.add(key)
            for role in roles:
                locks[role] = path, fd, original
        require(locks.keys() == pin.writers, "odoo-lock-roles")
        yield locks


def _route(row):
    require(type(row) is dict and set(row) == {
        "process", "service_generation", "loaded_executable", "tool_routes",
        "upstream_identity", "fallback_inventory",
    } and all(map(digest, row.values())), "odoo-route")
    return broker._declaration_digest(row)


@contextmanager
def supervised(pin, *, authority, ordered, configured, fetch, authenticated_digest, deadline_ns):
    """Consume trusted role-specific attestations without exporting lock handles.

    fetch returns a proposed JSON envelope. authenticated_digest must independently
    resolve a single role + nonce to the authenticated digest of that envelope.
    It never receives the proposed record or its hash. Neither input is an RPC.
    """
    require(type(authority) is Authority and type(authority.resources) is tuple
            and callable(authenticated_digest) and authenticated_digest is not fetch,
            "odoo-authority")
    require(type(deadline_ns) is int and 0 < deadline_ns - time.monotonic_ns() <= 30_000_000_000,
            "odoo-deadline")
    epoch = _clock().boot_id
    lock_set = broker._declaration_digest(sorted(pin.lock_ids))
    lease = deadline_ns

    def get(role):
        nonlocal lease
        start = _clock()
        require(epoch == start.boot_id and start.now_ns < lease, "odoo-lease")
        nonce = secrets.token_hex(32)
        row = json.loads(json.dumps(fetch(role, nonce), allow_nan=False))
        expected = authenticated_digest(role, nonce)
        require(digest(expected) and type(row) is dict and set(row) == {
            "role", "nonce", "binding", "resources", "locks", "configured",
            "selection", "observed_ns", "value",
        }, "odoo-evidence")
        require(row["role"] == role and row["nonce"] == nonce
                and row["locks"] == lock_set and row["configured"] == pin.configured
                and row["selection"] == pin.selection
                and broker._declaration_digest(row) == expected, "odoo-origin")
        end = _clock()
        require(epoch == end.boot_id and type(row["observed_ns"]) is int
                and start.now_ns <= row["observed_ns"] <= end.now_ns < lease, "odoo-stale")
        validate_claimed_binding(
            row["binding"], trusted_principal=authority.principal,
            trusted_node=authority.node, trusted_repo="arthexis/odoo-gelectriic",
            trusted_sha=authority.revision, trusted_source=authority.source,
            trusted_request_id=authority.request, declared_resources=row["resources"],
            trusted_resources=authority.resources, trusted_sample=end,
        )
        lease = min(lease, row["binding"]["lease_until_ns"])
        return row["value"]

    checkpoint = None

    def inventory(challenge):
        nonlocal checkpoint
        route = _route(get("route"))
        row = get("inventory")
        require(type(row) is dict and set(row) == {
            "inventory", "writers", "remote_upstream", "local_database", "local_filestore",
            "active_or_pending", "complete", "effect_index",
        } and type(row["writers"]) is list and row["writers"] == sorted(pin.writers)
            and digest(row["effect_index"]), "odoo-inventory")
        if checkpoint is None:
            checkpoint = row["effect_index"]
        require(row["effect_index"] == checkpoint, "odoo-checkpoint-changed")
        return challenge, Inventory(
            pin.selection, route, row["inventory"], frozenset(row["writers"]),
            row["remote_upstream"], row["local_database"], row["local_filestore"],
            row["active_or_pending"], row["complete"],
        )

    def ledger(role, challenge):
        rows = get(role)
        require(type(rows) is list and len(rows) <= 4096
                and all(type(row) is list and len(row) == 4 for row in rows), "odoo-index")
        index = tuple(map(tuple, rows))
        require(index_digest(index) == checkpoint and tuple(sorted(index)) == index, "odoo-checkpoint-mismatch")
        return challenge, index

    def config():
        value = configured()
        clock = _clock()
        require(clock.boot_id == epoch and clock.now_ns < lease, "odoo-lease")
        return value

    with _hold(pin, ordered) as locks:
        with observe_helper(pin, locks=locks, configured=config, inventory=inventory,
                            effects=lambda c: ledger("intent", c),
                            receipts=lambda c: ledger("settlement", c),
                            deadline_ns=deadline_ns) as sample:
            yield sample
