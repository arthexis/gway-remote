#!/usr/bin/env python3
"""Local root-only entry point, invoked from reviewed Ansible source."""
import argparse
import fcntl
import os
import pwd
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gway_remote.watchtower_lcd_credentials import provision

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-issue", action="store_true")
    parser.add_argument("--allow-rotate", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise PermissionError("local root required")
    account = pwd.getpwnam("ubuntu")
    directory = Path(account.pw_dir) / ".config/gway-lcd-sound"
    fd = os.open("/run/lock/gway-watchtower-lcd.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        changed = provision(database="/var/lib/gway-mcp-auth/credentials.sqlite3",
                            policy="/etc/gway-remote/lcd-sound-sources.json",
                            directory=directory, uid=account.pw_uid,
                            gid=account.pw_gid, allow_issue=args.allow_issue,
                            allow_rotate=args.allow_rotate)
        print("changed=true" if changed else "changed=false")
    finally:
        os.close(fd)

if __name__ == "__main__":
    main()
