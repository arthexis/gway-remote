"""Join a live Repo #31 owner reader to the unregistered local observer.

The same trusted single-process supervisor enters the native owner context
first. No provider lookup by caller-supplied name or loading from a checkout.
"""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import time

from .maintenance_odoo import _lock, _stamp, digest, require
from .maintenance_provider_facts import observe
from .mcp_installed_providers import INSTALL_DIR, MAX_MANIFEST_BYTES, discover_installed_providers


def _borrow(path, original):
    """Resolve only the already held descriptor. Never acquire, dup or unlock."""
    matches = []
    for name in os.listdir("/proc/self/fd"):
        try:
            current = os.fstat(int(name))
        except OSError as exc:
            # The descriptor opened to list /proc/self/fd has closed.
            if exc.errno != errno.EBADF:
                raise
            continue
        if os.path.samestat(current, original):
            matches.append(int(name))
    require(len(matches) == 1, "repo-lock-ambiguous")
    binding = path, matches[0], original
    _lock(*binding)
    return binding


def _manifest(revision, checksum, *, source="repo"):
    require(source in ("repo", "agentops"), "unknown-publication")
    path = Path(INSTALL_DIR) / (source + ".json")
    before = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(before.st_mode)
            and before.st_uid == 0 and not before.st_mode & 0o022
            and before.st_nlink == 1 and 0 < before.st_size <= MAX_MANIFEST_BYTES,
            "repo-manifest")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        data = f.read(MAX_MANIFEST_BYTES + 1)
        require(len(data) == before.st_size and hashlib.sha256(data).hexdigest() == checksum
                and _stamp(os.fstat(f.fileno())) == _stamp(before), "repo-manifest-content")
    rows = [r for r in discover_installed_providers() if r.source_id == source]
    require(len(rows) == 1 and rows[0].enabled is True and rows[0].revision == revision
            and _stamp(path.lstat()) == _stamp(before), "repo-installed-revision")


@contextmanager
def with_repo(*, native, revision, manifest_sha256, launchers, lock_stat, held, deadline_ns,
              pins, host, policy_path, policy_sha256):
    """Consume a trusted in-process reader, never a serialized attestation."""
    require(type(held) is dict and "repo" not in held and "repo" in pins
            and type(launchers) is int and 0 < launchers <= 4096
            and re.fullmatch("[0-9a-f]{40}", revision) and digest(manifest_sha256),
            "repo-plan")
    path = Path.home() / ".local/share/gway-repo/.deploy.lock"
    binding = _borrow(path, lock_stat)
    live = True
    with observe(held={**held, "repo": binding}, deadline_ns=deadline_ns, pins=pins,
                 host=host, policy_path=policy_path, policy_sha256=policy_sha256) as local:

        def sample():
            nonlocal live
            try:
                require(live, "repo-expired")
                local()
                _manifest(revision, manifest_sha256)
                nonce = secrets.token_hex(32)
                start = time.monotonic_ns()
                row = native(nonce)
                end = time.monotonic_ns()
                require(type(row) is dict and set(row) == {
                    "challenge", "observed_ns", "revision", "manifest_sha256", "lock",
                    "launchers", "external_effects", "backup_admitted",
                } and row["challenge"] == nonce and type(row["observed_ns"]) is int
                    and start <= row["observed_ns"] <= end < deadline_ns
                    and row["revision"] == revision and row["manifest_sha256"] == manifest_sha256
                    and row["lock"] == _lock(*binding)
                    and type(row["launchers"]) is int and row["launchers"] == launchers
                    and row["external_effects"] == "unverified"
                    and row["backup_admitted"] is False, "repo-observation")
                _manifest(revision, manifest_sha256)
                return local()
            except BaseException:
                live = False
                raise

        try:
            sample()
            yield sample
            sample()
        finally:
            live = False
