# Sourced by both managed 001 and standalone deploy.sh. fd 9 is the
# existing operator deploy/prune lock; no executor freeze or new lock.
operator_deploy_lock_open() {
  state_dir="$HOME/.local/state/gway-remote"
  if [ -L "$HOME/.local" ] || [ -L "$HOME/.local/state" ] ||
     [ -L "$state_dir" ] || [ -L "$state_dir/deploy.lock" ]; then
    echo "Unsafe GWay Remote deployment state path" >&2
    return 2
  fi
  if [ "${1:-}" = "inherited" ]; then
    # Never reopen the lock in the nested installer. The caller must
    # have passed the actual open descriptor, verified below.
    :
  else
    (umask 077; mkdir -p "$state_dir")
    if [ -e "$state_dir/deploy.lock" ] && [ ! -f "$state_dir/deploy.lock" ]; then
      echo "Unsafe GWay Remote deployment lock" >&2
      return 2
    fi
    (umask 077; : >> "$state_dir/deploy.lock")
    exec 9<>"$state_dir/deploy.lock"
  fi
  operator_deploy_lock_validate
}

operator_deploy_lock_validate() {
  # Check the descriptor itself, not an environment claim or mere path.
  # Existing cooperating paths hold this same named inode.
  /usr/bin/python3 - "$state_dir/deploy.lock" <<'PY'
import os
from pathlib import Path
import stat
import sys

try:
    path = Path(sys.argv[1])
    parent = path.parent
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("noncanonical lock path")
    directory = parent.lstat()
    named = path.lstat()
    held = os.fstat(9)
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o022
            or not stat.S_ISREG(held.st_mode) or held.st_uid != os.geteuid()
            or held.st_mode & 0o077 or held.st_nlink != 1
            or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)):
        raise ValueError("invalid operator deployment lock descriptor")
except (OSError, ValueError):
    print("Unsafe or missing GWay Remote deployment lock descriptor", file=sys.stderr)
    sys.exit(2)
PY
}
