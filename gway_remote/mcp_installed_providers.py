"""Discover administratively installed node-owned MCP providers.

The installation directory is the authorization boundary: there is no separate
source approval registry. Repository checkouts are never scanned.
"""
import json
import os
import re
import stat as modes
from pathlib import Path

from .mcp_source_registry import SourceRegistration

INSTALL_DIR = "/etc/gway-mcp-providers"
MAX_MANIFEST_BYTES = 8192
MAX_PROVIDERS = 32
# Version 1 is the deployed on-disk contract.
MANIFEST_SCHEMA_VERSION = 1
MANIFEST_FIELDS_V1 = frozenset({"source_id", "revision", "executable", "argv"})
MANIFEST_FIELDS_V2 = MANIFEST_FIELDS_V1 | {"deployment"}


ARTHEXIS_ROOT = Path("/opt/arthexis")
ARTHEXIS_BRIDGE = "/opt/arthexis/current/scripts/drive-provider-bridge.py"
ARTHEXIS_MANIFEST = {"source_id": "arthexis", "executable": ARTHEXIS_BRIDGE, "argv": [ARTHEXIS_BRIDGE]}


def _active_arthexis():
    """Resolve only this fixed declaration into the existing immutable runtime contract."""
    def trusted(path, kind):
        info = path.lstat()
        if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted Arthexis release")
        return info

    root = ARTHEXIS_ROOT
    for directory in (*reversed(root.parents), root, root / "releases"):
        trusted(directory, modes.S_ISDIR)
    pointer = root / "current"
    link = pointer.lstat()
    pending = root / ".activation-pending"
    if link.st_uid != 0 or not modes.S_ISLNK(link.st_mode) or os.path.lexists(pending):
        raise ValueError("unverified Arthexis activation")
    target = os.readlink(pointer)
    match = re.fullmatch(re.escape(str(root)) + r"/releases/([0-9a-f]{40})/source", target)
    if not match:
        raise ValueError("invalid Arthexis target")
    revision = match[1]
    source = Path(target)
    for directory in (source.parent, source, source / "scripts"):
        trusted(directory, modes.S_ISDIR)
    marker = source.parent / ".complete"
    bridge = source / "scripts/publications-provider-bridge.py"
    if not os.path.lexists(bridge):
        bridge = source / "scripts/drive-provider-bridge.py"
    if (trusted(marker, modes.S_ISREG).st_size != 41 or marker.read_bytes() != (revision + "\n").encode()
            or not trusted(bridge, modes.S_ISREG).st_mode & 0o111
            or not os.path.samestat(link, pointer.lstat()) or os.path.lexists(pending)):
        raise ValueError("incomplete Arthexis release")
    return dict(source_id="arthexis", revision=revision, executable=str(bridge), argv=[str(bridge)])


def discover_installed_providers(directory=INSTALL_DIR):
    root = Path(directory)
    if not root.exists() and not root.is_symlink():
        return ()
    stat = root.lstat()
    if not root.is_dir() or root.is_symlink() or stat.st_uid != 0 or stat.st_mode & 0o022:
        raise ValueError("untrusted provider installation directory")
    registrations = []
    entries = sorted(path for path in root.iterdir() if path.suffix == ".json" and path.name != "agentops.runtime.json")
    if len(entries) > MAX_PROVIDERS:
        raise ValueError("too many installed providers")
    for path in entries:
        if path.suffix != ".json":
            continue
        info = path.lstat()
        if not path.is_file() or path.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted provider manifest")
        if info.st_size > MAX_MANIFEST_BYTES:
            raise ValueError("oversized provider manifest")
        data = json.loads(path.read_bytes())
        if path.name == "arthexis.json" and data == ARTHEXIS_MANIFEST:
            # Keep unrelated providers discoverable during a guarded switch.
            if os.path.lexists(ARTHEXIS_ROOT / ".activation-pending"):
                continue
            data = _active_arthexis()
        elif path.name == "arthexis.json":
            # Never let a mutable current path masquerade as a pinned release.
            if (type(data) is not dict or set(data) != MANIFEST_FIELDS_V1
                    or type(data["revision"]) is not str
                    or not re.fullmatch(r"[0-9a-f]{40}", data["revision"])):
                raise ValueError("invalid legacy Arthexis manifest")
            bridge = str(ARTHEXIS_ROOT / "releases" / data["revision"] / "source/scripts/drive-provider-bridge.py")
            if os.path.lexists(ARTHEXIS_ROOT / ".activation-pending"):
                continue
            if data["executable"] == bridge.replace("/drive-provider-", "/publications-provider-"):
                if data != _active_arthexis():
                    raise ValueError("inactive publication provider")
            elif data["executable"] != bridge or data["argv"] != [bridge]:
                raise ValueError("invalid legacy Arthexis binding")
        if type(data) is not dict or set(data) not in (MANIFEST_FIELDS_V1, MANIFEST_FIELDS_V2):
            raise ValueError("invalid provider manifest")
        if path.stem != data["source_id"]:
            raise ValueError("provider manifest filename mismatch")
        executable = Path(data["executable"])
        # A managed release can be operator-owned; reject executables writable
        # by unrelated users, and never follow executable links.
        if executable.is_symlink() or not executable.is_file():
            raise ValueError("unsafe provider executable")
        executable_stat = executable.stat()
        if executable_stat.st_mode & 0o022 or not executable_stat.st_mode & 0o111:
            raise ValueError("unsafe provider executable")
        registrations.append(SourceRegistration(
            source_id=data["source_id"], revision=data["revision"],
            executable=data["executable"], argv=tuple(data["argv"]),
            run_as="arthe", enabled=True,
            deployment=data.get("deployment")))
    if len({r.source_id for r in registrations}) != len(registrations):
        raise ValueError("duplicate installed provider")
    return tuple(registrations)
