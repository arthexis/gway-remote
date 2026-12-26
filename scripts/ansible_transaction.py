"""Linux one-shot Ansible supervisor. Retain the caller's existing fd until ECHILD."""
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def adopt_orphans():
    # Detached grandchildren (even after setsid and close_fds) are reparented
    # here. This dedicated process has no other children or waiters.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot supervise Ansible descendants")
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def drain():
    orphaned = False
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        orphaned = True
        if pid:
            continue
        # Only signal adopted children. With no other waiter their PIDs
        # cannot be recycled before waitpid. Elevated helpers may require
        # a natural exit. Keep the descriptor until they actually exit.
        try:
            children = Path("/proc/thread-self/children").read_text().split()
        except OSError:
            children = []
        for child in children:
            try:
                os.kill(int(child), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.05)
    return orphaned


def publish(command, fd, **options):
    """The existing one-shot publisher is the final adoption boundary."""
    os.fstat(fd)
    adopt_orphans()
    try:
        subprocess.run(command, pass_fds=(fd,), check=True, start_new_session=True, **options)
    finally:
        unfinished = drain()
    if unfinished:
        raise RuntimeError("Ansible left processes outside its supervisors")


def supervise(argv, fd, timeout, parent):
    adopt_orphans()
    cancelled = False

    def cancel(*_):
        nonlocal cancelled
        cancelled = True

    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, cancel)
    deadline = time.monotonic() + timeout if timeout else None
    if cancelled or os.getppid() != parent:
        return 124
    process = subprocess.Popen(argv, start_new_session=True, pass_fds=(fd,))
    try:
        while True:
            if os.getppid() != parent or (deadline is not None and time.monotonic() >= deadline):
                cancelled = True
            if cancelled:
                # An unreaped leader pins its process group ID.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                break
            try:
                process.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        process.wait()
        orphaned = drain()
    if cancelled:
        return 124
    if orphaned:
        return 125
    return process.returncode if process.returncode >= 0 else 128 - process.returncode


def run(argv, fd, timeout):
    # Two holders of the SAME open file description. If the supervisor
    # dies, its entire subtree is adopted here. If this parent dies, the
    # supervisor still owns the fd and cancels on reparenting.
    os.fstat(fd)
    adopt_orphans()
    parent = os.getpid()
    cancelled = False

    def cancel(*_):
        nonlocal cancelled
        cancelled = True

    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, cancel)
    if cancelled:
        return 124
    child = os.fork()
    if not child:
        return supervise(argv, fd, timeout, parent)
    while True:
        pid, status = os.waitpid(child, os.WNOHANG)
        if pid:
            break
        if cancelled:
            os.kill(child, signal.SIGTERM)
        time.sleep(0.05)
    orphaned = drain()
    if cancelled:
        return 124
    if orphaned or not os.WIFEXITED(status):
        return 125
    return os.WEXITSTATUS(status)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[3:], int(sys.argv[1]), float(sys.argv[2])))
