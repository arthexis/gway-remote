"""Validate systemd's merged unit policy before service code can run."""
import subprocess
import sys

WRITERS = {
    "gateway": ("gway-mcp-gateway", {"/var/lib/gway-mcp-exec"}),
    "link": ("gway-mcp-auth", {"/var/lib/gway-mcp-auth"}),
    "health-monitor": ("root", {"/var/lib/gway-mcp-monitor", "/var/lib/gway-mcp-monitor-public"}),
}
CHECK = "/usr/local/libexec/gway-mcp-writer-policy"


def verify(unit, user, writable, check):
    keys = ("LoadState", "NeedDaemonReload", "User", "NoNewPrivileges", "ProtectSystem",
            "ReadWritePaths", "BindPaths", "ExecStartPre", "CapabilityBoundingSet",
            "StateDirectory", "LogsDirectory", "CacheDirectory", "ConfigurationDirectory")
    output = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--all", "--property=" + ",".join(keys), unit],
        text=True, timeout=8)
    props = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if (not set(keys) <= props.keys() or props["LoadState"] != "loaded"
            or props["NeedDaemonReload"] != "no" or props["User"] != user
            or props["ProtectSystem"] != "strict" or props["NoNewPrivileges"] != "yes"
            or set(props["ReadWritePaths"].split()) != writable
            or "cap_sys_admin" in props["CapabilityBoundingSet"].lower().split()
            or check not in props["ExecStartPre"]
            or any(props[key] for key in ("BindPaths", "StateDirectory", "LogsDirectory",
                                           "CacheDirectory", "ConfigurationDirectory"))):
        raise SystemExit("Unsafe effective MCP publication policy for " + unit)


if __name__ == "__main__":
    for role in sys.argv[1:]:
        verify("gway-mcp-" + role + ".service", *WRITERS[role], CHECK + " " + role)
