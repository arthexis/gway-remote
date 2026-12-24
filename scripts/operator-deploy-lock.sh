# Shared by managed 001, standalone deploy.sh and Watchtower. fd 9 is the
# existing operator deploy/prune lock; no executor freeze or new lock.
operator_deploy_lock_open() {
  operator_home=$(/usr/bin/python3 -c 'import os,pwd; print(pwd.getpwuid(os.getuid()).pw_dir)') || return 2
  if [ "${HOME:-}" != "$operator_home" ]; then
    echo "Deployment HOME differs from configured operator home" >&2
    return 2
  fi
  state_dir="$operator_home/.local/state/gway-remote"
  if [ -L "$HOME/.local" ] || [ -L "$HOME/.local/state" ] ||
     [ -L "$state_dir" ] || [ -L "$state_dir/deploy.lock" ]; then
    echo "Unsafe GWay Remote deployment state path" >&2
    return 2
  fi
  if [ "${1:-}" = "inherited" ]; then
    # Never reopen the lock in the nested installer. The caller must
    # have passed the actual open descriptor, verified below.
    :
  elif [ "${1:-}" = "existing" ]; then
    [ -f "$state_dir/deploy.lock" ] || { echo "Deployment lock disappeared" >&2; return 2; }
    exec 9<>"$state_dir/deploy.lock"
  else
    (umask 077; mkdir -p "$state_dir") || return 2
    if [ -e "$state_dir/deploy.lock" ] && [ ! -f "$state_dir/deploy.lock" ]; then
      echo "Unsafe GWay Remote deployment lock" >&2
      return 2
    fi
    (umask 077; : >> "$state_dir/deploy.lock") || return 2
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

# Only the outer canary installer waits. Other nodes and inherited descriptors fail fast.
operator_deploy_lock_acquire() {
  operator_deploy_lock_open "${1:-}" || return $?
  if [ "${1:-}" != inherited ] && [ "$(hostname -s)" = gway-001 ]; then
    echo "Waiting up to 900s for the 001 operator deployment lock" >&2
    flock -w 900 9 || { echo "001 deployment lock unavailable within 900s" >&2; return 3; }
  else
    flock -n 9 || { echo "GWay Remote deployment/prune already running" >&2; return 3; }
  fi
  operator_deploy_lock_validate
}

operator_deploy_lock_inode() {
  stat -Lc '%d:%i' /proc/self/fd/9
}
