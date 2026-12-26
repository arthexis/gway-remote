"""Unregistered local join for the held LCD/Sound observation protocol.

The owner supervisor authenticates reader code and pins before entry. The
native shared lock excludes managed publication only. Always require a
separate exclusive manager boundary and independent descendant measurements.
"""

import os
import re
import secrets
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .maintenance_odoo import _lock, _stamp, digest, require
from .maintenance_repo import with_repo


@dataclass(frozen=True)
class DisplayPin:
    revision: str
    payload_sha256: str
    release: tuple
    shared: tuple
    manager: tuple
    renderer: tuple


def _identity(pin):
    root = Path.home()
    lock = root / ".local/state/gway-lcd-sound/deploy.lock"
    release = root / ".local/share/gway-lcd-sound/releases" / pin.revision[:12]
    entry, target = lock.lstat(), release.lstat()
    require(
        lock.resolve(strict=True) == lock
        and release.resolve(strict=True) == release
        and stat.S_ISREG(entry.st_mode)
        and entry.st_nlink == 1
        and stat.S_IMODE(entry.st_mode) == 0o600
        and stat.S_ISDIR(target.st_mode)
        and entry.st_uid == target.st_uid == os.geteuid()
        and not target.st_mode & 0o022,
        "lcd-path",
    )
    require(
        (os.major(entry.st_dev), os.minor(entry.st_dev), entry.st_ino) == pin.shared
        and (target.st_dev, target.st_ino, target.st_ctime_ns, target.st_mtime_ns) == pin.release
        and (entry.st_dev, entry.st_ino) != pin.manager,
        "lcd-generation",
    )
    device = f"{pin.shared[0]:02x}:{pin.shared[1]:02x}:{pin.shared[2]}"
    expected = ["FLOCK", "ADVISORY", "READ", str(os.getpid()), device, "0", "EOF"]
    require(
        any(line.split()[1:] == expected for line in Path("/proc/locks").read_text().splitlines()),
        "lcd-shared-lock",
    )
    return _stamp(entry), _stamp(target)


@contextmanager
def with_display(*, pin, reader, repo):
    """Enter inside both native contexts. Discard all results if any exit fails."""
    require(
        type(pin) is DisplayPin
        and re.fullmatch("[0-9a-f]{40}", pin.revision)
        and digest(pin.payload_sha256)
        and type(pin.renderer) is tuple
        and len(pin.renderer) == 6
        and pin.renderer[:5] == ("loaded", "inactive", "dead", "0", "0")
        and type(pin.renderer[5]) is str
        and (not pin.renderer[5] or re.fullmatch("[0-9a-f]{32}", pin.renderer[5])),
        "lcd-renderer-not-proven-idle",
    )
    require(
        type(repo) is dict and "lcd_sound" in repo["pins"] and "lcd_sound" in repo["held"],
        "lcd-boundary",
    )
    manager = tuple(repo["held"]["lcd_sound"])
    deadline = repo["deadline_ns"]
    pid = os.getpid()
    live = True
    generation = _identity(pin)

    def guard():
        require(
            live
            and pid == os.getpid()
            and _lock(*manager) == pin.manager
            and generation == _identity(pin)
            and time.monotonic_ns() < deadline,
            "lcd-boundary-changed",
        )

    guard()
    with with_repo(**repo) as local:

        def sample():
            nonlocal live
            try:
                guard()
                local()
                guard()
                challenge = secrets.token_hex(32)
                start = time.monotonic_ns()
                row = reader(challenge)
                end = time.monotonic_ns()
                require(
                    row.challenge == challenge
                    and type(row.sampled_ns) is int
                    and start <= row.sampled_ns <= end < deadline
                    and row.lock_identity == pin.shared
                    and row.release_identity == pin.release
                    and row.revision == pin.revision
                    and row.payload_sha256 == pin.payload_sha256
                    and row.renderer == pin.renderer
                    and row.activation_pending is False
                    and row.restart_pending is False
                    and row.writer_coverage == "unknown"
                    and row.backup_admitted is False,
                    "lcd-observation",
                )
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
