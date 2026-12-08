#!/usr/bin/env python3
"""gway-slot-entry-v1: stable, pre-import fence for the fixed node relay.

Install outside the rotating slots, root-owned. The restricted sudo/SSH
policy must name this exact launcher; old direct module entry is not
certified by its presence alone.
"""
import fcntl
import os
from pathlib import Path
import stat
import sys


def main():
    if len(sys.argv)!=2:
        raise SystemExit("exact installation root required")
    root=Path(sys.argv[1])
    if not root.is_absolute() or root.is_symlink():
        raise SystemExit("invalid installation root")
    fd=os.open(root/".slot-entry.lock",os.O_RDONLY|os.O_NOFOLLOW)
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
        raise SystemExit("unsafe entry lock")
    try:
        fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("runtime maintenance in progress")
    if any(os.path.lexists(root/name) for name in (".slot-maintenance.json",".slot-bootstrap.json",".slot-start-blocked")):
        raise SystemExit("runtime maintenance in progress")
    os.set_inheritable(fd,True)
    os.environ["GWAY_MCP_SOURCE_POLICY"]="/etc/gway-mcp-gateway/sources.json"
    # No user-controlled module or command line. Preserve existing protocol
    # input/output and account validation; the lock survives exec.
    os.execv("/usr/bin/python3",["/usr/bin/python3","-B","-I","-c",
        "import sys;sys.path.insert(0,sys.argv.pop(1));from gway_remote.node_exec_protocol import main;sys.exit(main())",
        str(root)])


if __name__=="__main__":
    main()
