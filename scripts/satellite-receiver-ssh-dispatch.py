#!/usr/bin/python3 -I
"""Fixed SSH forced command for the independently approved node receiver route."""
import os
from pathlib import Path
import re
import socket
import stat
import sys

ROOT_WRAPPER = Path("/usr/local/libexec/gway-satellite-runtime-profile-root.sh")
SOURCE = "10.90.0.1"
NODES = {"gway-002": "10.90.0.4", "gway-005": "10.90.0.5"}


def parse_request(command, connection, hostname):
    # No shell parsing, quoting, options, stdin or gateway operation.
    match = re.fullmatch(r"gway-receiver-profile (node-plan|node-apply) (gway-002|gway-005) ([0-9a-f]{40})",
                         command)
    fields = connection.split()
    if not match or hostname not in NODES or len(fields) != 4:
        raise PermissionError("receiver maintenance request denied")
    phase, node, revision = match.groups()
    if node != hostname or fields[0] != SOURCE or fields[2] != NODES[node]:
        raise PermissionError("receiver maintenance request denied")
    return phase, node, revision


def trusted_wrapper(path=ROOT_WRAPPER):
    for directory in (path.parent, *path.parent.parents):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("untrusted receiver maintenance directory")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_nlink != 1:
        raise PermissionError("untrusted receiver maintenance wrapper")


def main():
    try:
        if len(sys.argv) != 1 or os.getuid() == 0 or os.getuid() != os.geteuid():
            raise PermissionError("receiver maintenance request denied")
        phase, node, revision = parse_request(os.environ.get("SSH_ORIGINAL_COMMAND", ""),
                                             os.environ.get("SSH_CONNECTION", ""),
                                             socket.gethostname().split(".", 1)[0])
        trusted_wrapper()
    except (OSError, ValueError, PermissionError):
        print("GWAY_RECEIVER_COMMAND_DENIED", file=sys.stderr)
        return 126
    # Never execute client stdin or use its environment. Existing sudo permission
    # invokes the fixed root-owned wrapper; no new sudoers or shell authority.
    with open(os.devnull, "rb") as stdin:
        os.dup2(stdin.fileno(), 0)
    os.execve("/usr/bin/sudo",
              ["/usr/bin/sudo", "-n", "/bin/bash", str(ROOT_WRAPPER), phase, node, revision],
              {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"})


if __name__ == "__main__":
    raise SystemExit(main())

