"""Local administrative publication for the existing read-only CSMS provider.

This adapter cannot add arbitrary sources, executables or commands. It neither
invokes the provider nor adds a gateway operation. The installed CSMS policy and
its active service are the eligibility boundary.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from .mcp_installed_providers import INSTALL_DIR, MAX_MANIFEST_BYTES
from .provider_manifest import parse_manifest
from .provider_registration_evidence import _artifact_digest

_POLICY = Path("/etc/ocpp-csms-mcp-policy.json")
_TOOLS = frozenset({"charger_list", "charger_status", "connector_list",
                    "event_list", "transaction_list"})


def _trusted_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("untrusted registry")


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate administrative declaration field")
    return result


def _read_admin_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > MAX_MANIFEST_BYTES):
            raise ValueError("untrusted administrative declaration")
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("oversized administrative declaration")
        return json.loads(raw, object_pairs_hook=_unique_pairs)


def _read_policy():
    policy = _read_admin_json(_POLICY)
    return (type(policy) is dict and set(policy) == {"enabled", "execute"}
            and policy["enabled"] is True and policy["execute"] is False)


def _active_service():
    """Read only the fixed systemd service, never execute manifest arguments."""
    import pwd
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "ocpp-csms.service", "--property=User,ActiveState,MainPID"],
        check=True, capture_output=True, text=True, timeout=3,
    )
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
    if fields.get("ActiveState") != "active" or fields.get("User") != "arthe":
        raise ValueError("CSMS is not an eligible active service")
    pid = int(fields["MainPID"])
    if pid <= 0:
        raise ValueError("invalid active service")
    proc = Path("/proc") / str(pid)
    owner = pwd.getpwnam("arthe")
    if proc.stat().st_uid != owner.pw_uid:
        raise ValueError("active service owner differs")
    with (proc / "cmdline").open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("active service arguments too large")
    argv = tuple(arg.decode() for arg in raw.split(b"\0") if arg)
    return Path(owner.pw_dir), pid, argv


def _binding(row, active):
    home, _, active_argv = active
    transport = row["transport"]
    # Stable current release of the one installed product. No arbitrary
    # re-routing, alternate application, command, or execute/deployment option.
    root = home / ".local/share/ocpp-csms"
    stable = root / "current/venv/bin/ocpp-csms-mcp"
    revision = row.get("revision")
    if not revision or transport["executable"] != str(stable):
        raise ValueError("unsupported provider binding")
    expected = root / "releases" / revision[:12] / "venv/bin/ocpp-csms-mcp"
    if stable.resolve(strict=True) != expected or expected.resolve(strict=True) != expected:
        raise ValueError("provider is not the active release")
    data = transport["argv"][2] if len(transport["argv"]) == 3 else ""
    if (transport["argv"] != [str(stable), "--data-dir", data]
            or not re.fullmatch(re.escape(str(home / "ocpp-csms-data/schemas")) + r"/[1-9][0-9]*", data)
            or Path(data).resolve(strict=True) != Path(data)):
        raise ValueError("unsupported provider arguments")
    writer = str(expected.with_name("ocpp-csms"))
    if (writer not in active_argv[:2]
            or active_argv.count("--data-dir") != 1
            or active_argv[active_argv.index("--data-dir") + 1:] == ()
            or active_argv[active_argv.index("--data-dir") + 1] != data
            or "serve" not in active_argv):
        raise ValueError("active writer binding differs")
    if _artifact_digest(expected) != transport["executable_sha256"]:
        raise ValueError("installed artifact digest differs")
    return {"source_id": "ocpp", "revision": revision, "executable": str(expected),
            "argv": [str(expected), "--data-dir", data]}


def _publish_new(directory, value):
    """Atomic first publication; never overwrite a different registration."""
    dest = directory / "ocpp.json"
    try:
        current = _read_admin_json(dest)
    except FileNotFoundError:
        current = None
    if current is not None:
        if current != value:
            raise ValueError("existing registration requires product reconciliation")
        return False
    content = (json.dumps(value, sort_keys=True) + "\n").encode()
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("oversized provider manifest")
    fd, name = tempfile.mkstemp(prefix=".ocpp-register-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o644)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic create-only operation: another publisher's revision or policy
        # is never overwritten, including in a concurrent first publication.
        os.link(name, dest, follow_symlinks=False)
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        os.unlink(name)
    return True


def register_local(raw, *, no_mutate=False):
    row, summary = parse_manifest(raw)
    if (row["source_id"] != "ocpp" or {t["name"] for t in row["tools"]} != _TOOLS
            or summary["read_count"] != len(_TOOLS) or summary["execute_count"] != 0):
        raise ValueError("no supported read-only provider contract")
    if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise ValueError("local administrative registration required")
    directory = Path(INSTALL_DIR)
    _trusted_directory(directory)
    if not _read_policy():
        raise ValueError("read-only registration is not enabled by existing CSMS policy")
    active = _active_service()
    value = _binding(row, active)
    try:
        current = _read_admin_json(directory / "ocpp.json")
    except FileNotFoundError:
        current = None
    if current is not None and current != value:
        raise ValueError("existing registration requires product reconciliation")
    # Revalidate active service and policy, even for a no-mutate plan.
    if (active != _active_service() or not _read_policy()
            or value != _binding(row, active)):
        raise ValueError("provider eligibility changed")
    changed = False if no_mutate else _publish_new(directory, value)
    registered = current is not None or not no_mutate
    return {**summary, "status": "registered" if registered else "registration_planned",
            "artifact_verification": "digest_matched", "registered": registered,
            "changed": changed, "runtime_catalog_verification": "not_checked"}
