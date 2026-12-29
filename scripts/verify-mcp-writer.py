"""Validate systemd's merged unit policy before service code can run."""
from pathlib import Path
import subprocess
import sys

WRITERS = {
    "gateway": ("gway-mcp-gateway", {"/var/lib/gway-mcp-exec"}),
    "link": ("gway-mcp-auth", {"/var/lib/gway-mcp-auth"}),
    "health-monitor": ("root", {"/var/lib/gway-mcp-monitor", "/var/lib/gway-mcp-monitor-public"}),
}
CHECK = "/usr/local/libexec/gway-mcp-writer-policy"


def verify(unit, user, writable, check, *, restore=None):
    keys = ("LoadState", "FragmentPath", "AmbientCapabilities", "User", "NoNewPrivileges", "ProtectSystem",
            "ReadWritePaths", "BindPaths", "ExecStartPre", "CapabilityBoundingSet",
            "StateDirectory", "LogsDirectory", "CacheDirectory", "ConfigurationDirectory")
    output = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--all", "--property=" + ",".join(keys), unit],
        text=True, timeout=8)
    props = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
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
