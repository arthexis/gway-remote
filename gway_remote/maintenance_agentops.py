"""Local-only AgentOps #255/#258 integration. Never admit or start work."""

import os
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .maintenance_lcd import with_display
from .maintenance_odoo import _lock, _stamp, digest, require
from .maintenance_repo import _borrow, _manifest


@dataclass(frozen=True)
class AgentPin:
    revision: str
    previous: str
    manifest: str
    history: str
    release: tuple
    lock: tuple
    checkpoint: str
    slots: int
    units: frozenset


@contextmanager
def with_agentops(*, pin, native, display):
    """All three native readers must already be held by the trusted owner."""
    require(
        type(pin) is AgentPin
        and re.fullmatch("[a-f0-9]{40}", pin.revision)
        and re.fullmatch("[a-f0-9]{40}", pin.previous)
        and pin.revision != pin.previous
        and all(map(digest, (pin.manifest, pin.history, pin.checkpoint)))
        and type(pin.slots) is int
        and 1 <= pin.slots <= 8
        and type(pin.units) is frozenset
        and len(pin.units) == 8,
        "agentops-plan",
    )
    repo = dict(display["repo"])
    require(
        "agentops" not in repo["held"]
        and "agentops" in repo["pins"]
        and repo["pins"]["agentops"].active_link is not None,
        "agentops-boundary",
    )
    root = Path.home() / ".local/share/gway-agent-ops"
    path = root / ".deploy.lock"
    original = path.lstat()
    require(_stamp(original) == pin.lock, "agentops-lock")
    binding = _borrow(path, original)
    repo["held"] = {**repo["held"], "agentops": binding}
    deadline = repo["deadline_ns"]
    pid = os.getpid()
    live = True
    previous = None

    def guard():
        require(
            live
            and pid == os.getpid()
            and time.monotonic_ns() < deadline
            and _lock(*binding) == pin.lock[:2],
            "agentops-expired",
        )
        _manifest(pin.revision, pin.manifest, source="agentops")

    with with_display(**{**display, "repo": repo}) as local:

        def sample():
            nonlocal live, previous
            try:
                guard()
                local()
                guard()
                nonce = secrets.token_hex(32)
                start = time.monotonic_ns()
                reading = native(nonce)
                end = time.monotonic_ns()
                row = reading.release
                require(
                    type(row.sampled_ns) is int
                    and start <= row.sampled_ns <= end < deadline
                    and row.challenge == nonce
                    and row.revision == pin.revision
                    and row.previous == pin.previous
                    and row.manifest_sha256 == pin.manifest
                    and row.history_sha256 == pin.history
                    and row.release_identity == pin.release
                    and row.lock_identity
                    == (
                        original.st_dev,
                        original.st_ino,
                        original.st_ctime_ns,
                        original.st_mtime_ns,
                    )
                    and reading.evidence_sha256 == pin.checkpoint
                    and type(reading.slots) is int
                    and reading.slots == pin.slots
                    and reading.durable_effects == row.durable_effects == "unknown"
                    and row.external_writers_covered is False
                    and row.backup_admitted is False
                    and reading.backup_admitted is False,
                    "agentops-observation",
                )
                units = row.unit_transitions + tuple(x[0] for x in reading.reconcile_transitions)
                require(
                    len(units) == len(pin.units)
                    and {name for name, _ in units} == pin.units
                    and all(type(transition) is int and transition >= 0 for _, transition in units)
                    and (previous is None or previous == units),
                    "agentops-transition",
                )
                previous = units
                guard()
                result = local()
                guard()
                return result
            except BaseException:
                live = False
                raise

        try:
            sample()
            yield sample
            sample()
        finally:
            live = False
