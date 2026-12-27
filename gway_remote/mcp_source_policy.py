"""Load identical, operator-provisioned MCP source policy on both hosts.

The policy file is an explicitly configured, root-owned, immutable-by-service
artifact. A missing file never enables a source. No network discovery or
caller-controlled configuration is accepted.
"""
import hashlib
import json
from pathlib import Path

from .mcp_source_registry import SourceRegistration, compose_source_catalog
from .mcp_tool_scope import required_scope

MAX_POLICY = 65536
MAX_SOURCES = 16


def load_source_policy(path, *, expected_sha256, builtins=()):
    if type(path) is not str or not path.startswith("/etc/gway-mcp-gateway/"):
        raise ValueError("source policy must live in the protected configuration directory")
    if type(expected_sha256) is not str or len(expected_sha256) != 64 or any(
            ch not in "0123456789abcdef" for ch in expected_sha256):
        raise ValueError("source policy checksum required")
    file = Path(path)
    if file.is_symlink():
        raise ValueError("source policy symlink denied")
    stat = file.stat()
    if not file.is_file() or stat.st_uid != 0 or stat.st_mode & 0o022:
        raise ValueError("source policy must be root owned and non-writable by service")
    with file.open("rb") as stream:
        raw = stream.read(MAX_POLICY + 1)
    if len(raw) > MAX_POLICY or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("source policy digest mismatch")
    return _decode_policy(json.loads(raw))


def _registration(data):
    """Accept the legacy read marker only at the policy file boundary."""
    fields = {"source_id", "revision", "executable", "argv", "run_as", "enabled"}
    if type(data) is not dict or set(data) not in (fields, fields | {"permission"}):
        raise ValueError("invalid registration")
    if data.get("permission", "read") != "read":
        raise ValueError("invalid legacy source permission")
    if type(data["argv"]) is not list:
        raise ValueError("invalid fixed argv")
    values = {key: data[key] for key in fields}
    values["argv"] = tuple(data["argv"])
    return SourceRegistration(**values)


def _decode_policy(policy):
    """Decode pinned registrations. Callers compose catalogs with their own builtins."""
    if type(policy) is not dict or set(policy) != {"version", "sources"} or policy["version"] not in (1, 2):
        raise ValueError("invalid source policy")
    if type(policy["sources"]) is not list or len(policy["sources"]) > MAX_SOURCES:
        raise ValueError("invalid source registry")
    fields = {"registration", "tools"} if policy["version"] == 1 else {"registration"}
    registrations, approved = {}, {}
    for item in policy["sources"]:
        if type(item) is not dict or set(item) != fields:
            raise ValueError("invalid source entry")
        registration = _registration(item["registration"])
        key = registration.source_id
        if key in registrations:
            raise ValueError("duplicate source")
        registrations[key] = registration
        if registration.enabled:
            approved[key] = item.get("tools", [])
        elif item.get("tools"):
            raise ValueError("disabled source cannot advertise tools")
    return tuple(registrations.values()), approved


def policy_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def classify_source_catalog(registration, discovered):
    """Classify provider-declared scopes; unknown defaults to execute."""
    if not isinstance(registration, SourceRegistration) or not registration.enabled:
        raise ValueError("registered enabled source required")
    if type(discovered) is not list or len(discovered) > 64:
        raise ValueError("invalid discovered catalog")
    names = set()
    readonly, execute = [], []
    for tool in discovered:
        if type(tool) is not dict or type(tool.get("name")) is not str:
            raise ValueError("invalid discovered tool")
        name = tool["name"]
        if name in names:
            raise ValueError("duplicate discovered tool")
        names.add(name)
        if required_scope(tool) == "read":
            readonly.append(tool)
        else:
            execute.append(tool)
    compose_source_catalog((), (registration,), {registration.source_id: discovered})
    return {
        "read": sorted(readonly, key=lambda tool: tool["name"]),
        "execute_required": sorted(execute, key=lambda tool: tool["name"]),
    }


def propose_readonly_catalog(registration, discovered):
    """Select all read tools; execute-required tools are classified but withheld."""
    return classify_source_catalog(registration, discovered)["read"]
