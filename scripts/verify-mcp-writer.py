"""Validate systemd's merged unit policy before service code can run."""
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys

WRITERS = {
    "gateway": ("gway-mcp-gateway", {"/var/lib/gway-mcp-exec"}),
    "link": ("gway-mcp-auth", {"/var/lib/gway-mcp-auth"}),
    "health-monitor": ("root", {"/var/lib/gway-mcp-monitor", "/var/lib/gway-mcp-monitor-public"}),
}
CHECK = "/usr/local/libexec/gway-mcp-writer-policy"


GATEWAY = "gway-mcp-gateway.service"
SYSTEM_UNITS = Path("/etc/systemd/system")
CURRENT = Path("/opt/gway-mcp/current")
PACKAGE = "deploy/mcp-bearer"
# This deployed predecessor shipped its gateway extensions in the flat layout.
FLAT_RESTORE = "8463712ebeb3b2ba366a5848fe2164755944c505"


def protected_bytes(path, limit=32768):
    """Only root-owned files reached through non-writable, real directories."""
    for parent in reversed(path.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("unsafe policy directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644 or info.st_size > limit):
            raise ValueError("unsafe policy file")
        return stream.read(limit + 1)


def extension_writes(data):
    """Support literal service paths only. Never interpret resets or specifiers."""
    section = None
    for line in data.decode().splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        if line.endswith("\\"):
            raise ValueError("unsupported continuation")
        if line.startswith("ReadWritePaths"):
            match = re.fullmatch(r"ReadWritePaths=(-?)(/var/lib/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)", line)
            if section != "[Service]" or not match:
                raise ValueError("unsupported write declaration")
            yield match.groups()


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous manifest")
    return result


def gateway_writes(props, base, restoring):
    # Use the selected immutable release, including its predecessor after rollback.
    target = os.readlink(CURRENT)
    if not re.fullmatch(r"releases/[0-9a-f]{40}", target) or CURRENT.lstat().st_uid != 0:
        raise ValueError("unsafe runtime pointer")
    release = CURRENT.parent / target
    manifest = json.loads(protected_bytes(release / "manifest.json", 2**21), object_pairs_hook=unique_keys)
    if (set(manifest) != {"revision", "sha256"} or manifest["revision"] != release.name
            or not isinstance(manifest["sha256"], dict)):
        raise ValueError("invalid runtime identity")

    def reviewed(name, installed):
        data = protected_bytes(release / name)
        if (hashlib.sha256(data).hexdigest() != manifest["sha256"][name]
                or protected_bytes(installed) != data):
            raise ValueError("policy differs from selected release")
        return data

    fragment = SYSTEM_UNITS / GATEWAY
    if props["FragmentPath"] != str(fragment) or props["NeedDaemonReload"] != "no":
        raise ValueError("unexpected or stale unit")
    reviewed(f"{PACKAGE}/{GATEWAY}", fragment)
    directory = GATEWAY + ".d"
    source = PACKAGE if restoring and release.name == FLAT_RESTORE else f"{PACKAGE}/{directory}"
    expected = base.copy()
    actual = props["ReadWritePaths"].split()
    loaded = props["DropInPaths"].split()
    for name in manifest["sha256"]:
        if not re.fullmatch(re.escape(source) + r"/[0-9]+-[a-zA-Z0-9_-]+\.conf", name):
            continue
        installed = SYSTEM_UNITS / directory / Path(name).name
        if str(installed) not in loaded:
            continue
        for optional, path in extension_writes(reviewed(name, installed)):
            expected.add(optional + path if optional + path in actual else path)
    if len(actual) != len(expected) or os.readlink(CURRENT) != target:
        raise ValueError("unexpected gateway write policy")
    return expected


def verify(unit, user, writable, check, *, restore=None):
    keys = ("LoadState", "FragmentPath", "AmbientCapabilities", "User", "NoNewPrivileges", "ProtectSystem",
            "ReadWritePaths", "BindPaths", "ExecStartPre", "CapabilityBoundingSet",
            "StateDirectory", "LogsDirectory", "CacheDirectory", "ConfigurationDirectory")
    if unit == GATEWAY:
        keys += ("DropInPaths", "NeedDaemonReload")
    output = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--all", "--property=" + ",".join(keys), unit],
        text=True, timeout=8)
    props = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if unit == GATEWAY:
        props.setdefault("DropInPaths", "")  # Missing evidence grants no extensions.
        try:
            writable = gateway_writes(props, writable, restore is not None)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise SystemExit("Unverified MCP gateway write policy") from None
    # Query the effective loaded policy. A timestamp flag alone cannot
    # certify permissions or tell whether a drop-in changed the write set.
    legacy = False
    if restore is not None:
        original = restore / unit
        if props.get("FragmentPath") != str(original):
            raise SystemExit("Unexpected restored MCP fragment")
        legacy = CHECK not in original.read_text()
        if legacy:
            props.setdefault("ExecStartPre", "")  # Empty command arrays may be omitted.
    if (not set(keys) <= props.keys() or props["LoadState"] != "loaded"
            or props["User"] != user
            or props["ProtectSystem"] != "strict" or props["NoNewPrivileges"] != "yes"
            or set(props["ReadWritePaths"].split()) != writable
            or props["AmbientCapabilities"]
            or (not legacy and "cap_sys_admin" in props["CapabilityBoundingSet"].lower().split())
            or (bool(props["ExecStartPre"]) if legacy else check not in props["ExecStartPre"])
            or any(props[key] for key in ("BindPaths", "StateDirectory", "LogsDirectory",
                                           "CacheDirectory", "ConfigurationDirectory"))):
        raise SystemExit("Unsafe effective MCP publication policy for " + unit)


if __name__ == "__main__":
    restoring = sys.argv[1:2] == ["--restore"]
    for role in sys.argv[2 if restoring else 1:]:
        verify("gway-mcp-" + role + ".service", *WRITERS[role], CHECK + " " + role,
               restore=Path("/etc/systemd/system") if restoring else None)
