"""Local evidence for an already installed provider; never modify discovery.

The installed registry remains the authority. A proposed manifest can only
describe that same binding; its tool annotations are not runtime attestation.
"""
import hashlib
import os
import stat
from pathlib import Path

from .mcp_installed_providers import discover_installed_providers
from .provider_manifest import parse_manifest


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_uid, info.st_gid)


def _artifact_digest(path):
    """Stream only the existing registered regular executable; do not run it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_mode & 0o022
                or not before.st_mode & 0o111):
            raise ValueError("untrusted installed artifact")
        digest = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError("installed artifact changed")
            digest.update(chunk)
            remaining -= len(chunk)
        if stream.read(1) or _fingerprint(os.fstat(stream.fileno())) != _fingerprint(before):
            raise ValueError("installed artifact changed")
        if _fingerprint(Path(path).lstat()) != _fingerprint(before):
            raise ValueError("installed artifact changed")
    return digest.hexdigest()


def verify_installed(raw):
    """Match an existing installation and its bytes without adding authority."""
    row, summary = parse_manifest(raw)
    registrations = discover_installed_providers()
    matches = [item for item in registrations if item.source_id == row["source_id"]]
    if len(matches) != 1:
        raise ValueError("provider is not installed")
    installed = matches[0]
    transport = row["transport"]
    if (not installed.enabled or row.get("revision") != installed.revision
            or tuple(transport["argv"][1:]) != installed.argv[1:]):
        raise ValueError("installed provider binding differs")
    # The modern declaration may name the stable current path while the
    # installed registry identifies the immutable release. Resolve only to
    # compare identities; the file hashed is the already-registered executable.
    proposed_path = Path(transport["executable"])
    installed_path = Path(installed.executable)
    resolved = installed_path.resolve(strict=True)
    if proposed_path.resolve(strict=True) != resolved:
        raise ValueError("installed provider binding differs")
    if _artifact_digest(installed_path) != transport["executable_sha256"]:
        raise ValueError("installed artifact digest differs")
    if (proposed_path.resolve(strict=True) != resolved
            or installed_path.resolve(strict=True) != resolved):
        raise ValueError("installed provider changed")
    if discover_installed_providers() != registrations:
        raise ValueError("installed provider registry changed")
    return {**summary, "status": "installed_binding_verified",
            "artifact_verification": "digest_matched",
            "registered": True, "changed": False,
            "runtime_catalog_verification": "not_checked"}
