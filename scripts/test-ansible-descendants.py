"""Hosted Linux fixture. No external inventory, credentials, or service changes."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SUPERVISOR = Path(__file__).with_name("ansible_transaction.py").resolve()
WORKER = """
import os, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
child = subprocess.Popen([sys.executable, str(root / 'late.py'), str(root)],
                         close_fds=True, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
(root / 'started').write_text(str(child.pid))
for _ in range(200):
    if (root / 'parent-timeout').exists():
        break
    time.sleep(0.05)
"""
LATE = """
import fcntl, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
root = Path(sys.argv[1])
(root / 'ready').touch()
for _ in range(400):
    if (root / 'release').exists():
        with (root / 'transaction').open() as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (root / 'late-write').touch()
        break
    time.sleep(0.05)
"""


def exercise(mode):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "worker.py").write_text(WORKER)
        (root / "late.py").write_text(LATE)
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": [
            {"ansible.builtin.command": {"argv": [sys.executable, str(root / "worker.py"), folder]}}
        ]}]
        (root / "play.json").write_text(json.dumps(play))
        playbook = ["ansible-playbook", "-i", "localhost,", "-c", "local", str(root / "play.json")]
        with (root / "transaction").open("w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            fd = holder.fileno()
            if mode == "control":
                try:
                    subprocess.run(playbook, pass_fds=(fd,), timeout=5, check=True)
                except subprocess.TimeoutExpired:
                    # Ansible forks can still own copies of the descriptor.
                    # Allow the module to finish while the detached writer waits.
                    (root / "parent-timeout").touch()
                else:
                    raise AssertionError("expected the original launcher to time out")
            else:
                command = [sys.executable, "-IB", str(SUPERVISOR), str(fd), "5", *playbook]
                with subprocess.Popen(command, pass_fds=(fd,)) as process:
                    holder.close()  # Only the real supervisor keeps the transaction.
                    if mode == "cancel":
                        for _ in range(80):
                            if (root / "ready").exists():
                                break
                            time.sleep(0.05)
                        process.terminate()
                    assert process.wait(timeout=15) == 124
            assert (root / "ready").exists(), "Ansible never started the detached writer"
        with (root / "transaction").open() as next_writer:
            for _ in range(100):
                try:
                    fcntl.flock(next_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if mode != "control":
                        raise
                    time.sleep(0.05)
            else:
                raise AssertionError("Ansible forks did not release the fixture descriptor")
        child = int((root / "started").read_text())
        if mode != "control":
            assert not Path(f"/proc/{child}").exists(), "writer survived transaction release"
        (root / "release").touch()
        for _ in range(20):
            if (root / "late-write").exists():
                break
            time.sleep(0.05)
        assert (root / "late-write").exists() == (mode == "control")
        print("ansible-descendants", mode, "late-write", (root / "late-write").exists(), flush=True)


def elevated_helper():
    # Exercise the exact SSH -c entry point. The bounded helper only sleeps
    # and prints its identity. It cannot be killed by the unprivileged guard.
    import select
    assert os.geteuid() != 0
    helper = "import os,time,signal; signal.signal(signal.SIGHUP, signal.SIG_IGN); print(os.getpid(), os.geteuid(), flush=True); time.sleep(2)"
    with tempfile.TemporaryFile() as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        fd = holder.fileno()
        # Reopen rather than dup so the contender has its own flock identity.
        with open(f"/proc/self/fd/{fd}", "rb") as contender:
            command = [sys.executable, "-IB", "-c", SUPERVISOR.read_text(), str(fd), "10",
                       "sudo", "-n", "/usr/bin/python3", "-IB", "-c", helper]
            with subprocess.Popen(command, pass_fds=(fd,), stdout=subprocess.PIPE, text=True) as guard:
                holder.close()
                assert select.select([guard.stdout], [], [], 5)[0]
                pid, uid = map(int, guard.stdout.readline().split())
                assert uid == 0
                guard.terminate()
                time.sleep(0.35)
                assert guard.poll() is None and Path(f"/proc/{pid}").exists()
                try:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise AssertionError("transaction released during elevated work")
                assert guard.wait(timeout=8) == 124
                assert not Path(f"/proc/{pid}").exists()
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("ansible-descendants elevated helper drained before next writer", flush=True)


elevated_helper()
for case in ("control", "timeout", "cancel"):
    exercise(case)
