"""Hosted Linux fixture. No external inventory, credentials, or service changes."""
import fcntl
import json
import os
import signal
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
            if mode == "kill-both":
                # Kill the supervisor pair as one group after the detached
                # descendant has escaped their session and closed the fd.
                launcher = """
import os, runpy, subprocess, sys
from pathlib import Path
script, folder, number = sys.argv[1:4]
fd = int(number)
try:
    runpy.run_path(script)["publish"](
        [sys.executable, "-c", "import os,sys; from pathlib import Path; "
         "Path(sys.argv[1]).write_text(str(os.getpid())); os.execv(sys.executable,sys.argv[2:])",
         str(Path(folder) / 'parent'), sys.executable, "-IB", script, number, "15", *sys.argv[4:]],
        fd)
except subprocess.CalledProcessError:
    sys.exit(125)
"""
                with subprocess.Popen([sys.executable, "-IB", "-c", launcher, str(SUPERVISOR),
                                       folder, str(fd), *playbook], pass_fds=(fd,)) as publisher:
                    holder.close()
                    for _ in range(200):
                        if (root / "ready").exists():
                            break
                        time.sleep(0.05)
                    assert (root / "ready").exists()
                    os.killpg(int((root / "parent").read_text()), signal.SIGKILL)
                    assert publisher.wait(timeout=15) == 125
            elif mode == "control":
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
                    if mode in ("cancel", "kill-supervisor", "kill-parent"):
                        for _ in range(80):
                            if (root / "ready").exists():
                                break
                            time.sleep(0.05)
                        assert (root / "ready").exists()
                        if mode == "kill-supervisor":
                            children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
                            supervisor, = children.read_text().split()
                            os.kill(int(supervisor), signal.SIGKILL)
                        elif mode == "kill-parent":
                            process.kill()
                        else:
                            process.terminate()
                    expected = {"kill-supervisor": 125, "kill-parent": -signal.SIGKILL}
                    assert process.wait(timeout=15) == expected.get(mode, 124)
            assert (root / "ready").exists(), "Ansible never started the detached writer"
        with (root / "transaction").open() as next_writer:
            for _ in range(100):
                try:
                    fcntl.flock(next_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if mode not in ("control", "kill-parent"):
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


def independent_services():
    # Exercise services deliberately launched outside the supervisor tree.
    # Map their declared state directories to a disposable fixture. Leave
    # PrivateTmp off so even the root probe sees the same publication.
    units = SUPERVISOR.parents[1] / "deploy/mcp-bearer"
    scopes = {
        "gateway": ["/var/lib/gway-mcp-exec"],
        "link": ["/var/lib/gway-mcp-auth"],
        "health-monitor": ["/var/lib/gway-mcp-monitor", "/var/lib/gway-mcp-monitor-public"],
    }
    probe = """
import errno, sys, time
from pathlib import Path
root = Path(sys.argv[1])
state = root / sys.argv[2]
for _ in range(300):
    if (root / 'release').exists():
        break
    time.sleep(0.05)
else:
    raise SystemExit(1)
try:
    (root / ('published-' + state.name)).touch()
except OSError as exc:
    if exc.errno != errno.EROFS:
        raise
    outcome = 'read-only'
else:
    outcome = 'writable'
(state / 'result').write_text(outcome)
"""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        tasks = []
        for name in ("control", *scopes):
            state = root / name
            state.mkdir()
            argv = ["sudo", "-n", "systemd-run", "--collect", "--quiet",
                    "--property=Type=exec", "--property=RuntimeMaxSec=25s"]
            if name != "control":
                lines = (units / f"gway-mcp-{name}.service").read_text().splitlines()
                assert "ProtectSystem=strict" in lines and "NoNewPrivileges=true" in lines
                assert [v.split("=", 1)[1] for v in lines if v.startswith("ReadWritePaths=")] == scopes[name]
                if name == "health-monitor":
                    assert "CapabilityBoundingSet=~CAP_SYS_ADMIN" in lines
                else:
                    argv.append("--uid=" + str(os.getuid()))
                argv += ["--property=" + v for v in lines if v.startswith(
                    ("ProtectSystem=", "NoNewPrivileges=", "CapabilityBoundingSet="))]
                argv.append("--property=ReadWritePaths=" + str(state))
            argv += ["/usr/bin/python3", "-IB", "-c", probe, folder, name]
            tasks.append({"ansible.builtin.command": {"argv": argv}})
        play = root / "units.json"
        play.write_text(json.dumps([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
        with (root / "transaction").open("w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            fd = holder.fileno()
            subprocess.run([sys.executable, "-IB", str(SUPERVISOR), str(fd), "30",
                            "ansible-playbook", "-i", "localhost,", "-c", "local", str(play)],
                           pass_fds=(fd,), check=True, timeout=40)
        (root / "release").touch()
        for name in ("control", *scopes):
            result = root / name / "result"
            for _ in range(100):
                if result.exists() and result.stat().st_size:
                    break
                time.sleep(0.05)
            assert result.read_text() == ("writable" if name == "control" else "read-only")
            assert (root / ("published-" + name)).exists() == (name == "control")
            print("independent-service", name, result.read_text(), flush=True)


def lost_before_launch():
    # Model reparenting before Popen in a dedicated process. The executable
    # deliberately does not exist: attempting to launch it fails the test.
    code = """
import os, runpy, sys
supervise = runpy.run_path(sys.argv[1])["supervise"]
assert supervise(["/missing-ansible-fixture"], 0, 1, os.getpid()) == 124
"""
    subprocess.run([sys.executable, "-IB", "-c", code, str(SUPERVISOR)], check=True)


def local_overrides():
    import runpy
    import uuid
    policy = SUPERVISOR.with_name("verify-mcp-writer.py")
    verify = runpy.run_path(str(policy))["verify"]
    unit = "gway-ci-writer-" + uuid.uuid4().hex + ".service"
    base = Path("/run/systemd/system") / unit
    drop = Path(str(base) + ".d") / "90-fixture.conf"

    def sudo(*args, data=None):
        subprocess.run(["sudo", "-n", *args], input=data, text=True, check=True,
                       stdout=subprocess.DEVNULL, timeout=15)

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        script = root / "policy.py"
        state = root / "state"
        state.mkdir()
        script.write_text(policy.read_text().split('if __name__ == "__main__":')[0] +
                          f"verify({unit!r}, 'root', {{{str(state)!r}}}, {str(script)!r})")
        content = f"""[Service]
Type=oneshot
User=root
ProtectSystem=strict
NoNewPrivileges=true
CapabilityBoundingSet=~CAP_SYS_ADMIN
ReadWritePaths={state}
ExecStartPre=/usr/bin/python3 -IB {script}
ExecStart=/usr/bin/touch {state}/started
"""
        try:
            sudo("tee", str(base), data=content)
            sudo("mkdir", str(drop.parent))
            for change in ("Environment=FIXTURE=1", "ProtectSystem=false",
                           f"ReadWritePaths={root}", "ExecStartPre="):
                sudo("tee", str(drop), data="[Service]\n" + change + "\n")
                sudo("systemctl", "daemon-reload")
                applied = subprocess.check_output(["systemctl", "show", "--property=DropInPaths", "--value", unit], text=True)
                assert str(drop) in applied.split(), applied
                try:
                    verify(unit, "root", {str(state)}, str(script))
                    admitted = True
                except SystemExit:
                    admitted = False
                if admitted != change.startswith("Environment="):
                    subprocess.run(["systemctl", "show", "--all",
                                    "--property=LoadState,FragmentPath,AmbientCapabilities,User,NoNewPrivileges,ProtectSystem,ReadWritePaths,BindPaths,ExecStartPre,CapabilityBoundingSet,StateDirectory,LogsDirectory,CacheDirectory,ConfigurationDirectory",
                                    unit], check=True)
                assert admitted == change.startswith("Environment="), change
                if admitted:
                    sudo("systemctl", "start", unit)
                    assert (state / "started").exists()
                    (state / "started").unlink()
                elif change != "ExecStartPre=":
                    result = subprocess.run(["sudo", "-n", "systemctl", "start", unit], timeout=15)
                    assert result.returncode and not (state / "started").exists()
                print("local-override", change.split("=")[0], "admitted", admitted, flush=True)
            # A restored pre-upgrade unit has no pre-start command at all.
            sudo("tee", str(base), data=content.replace(f"ExecStartPre=/usr/bin/python3 -IB {script}\n", ""))
            sudo("tee", str(drop), data="[Service]\nEnvironment=FIXTURE=1\n")
            sudo("systemctl", "daemon-reload")
            verify(unit, "root", {str(state)}, str(script), restore=base.parent)
            sudo("tee", str(drop), data=f"[Service]\nReadWritePaths={root}\n")
            sudo("systemctl", "daemon-reload")
            try:
                verify(unit, "root", {str(state)}, str(script), restore=base.parent)
            except SystemExit:
                print("legacy-rollback unsafe write path rejected", flush=True)
            else:
                raise AssertionError("unsafe legacy rollback")
        finally:
            subprocess.run(["sudo", "-n", "systemctl", "reset-failed", unit], check=False)
            sudo("rm", "-f", str(drop), str(base))
            sudo("rmdir", str(drop.parent))
            sudo("systemctl", "daemon-reload")


local_overrides()
lost_before_launch()
independent_services()
elevated_helper()
for case in ("control", "timeout", "cancel", "kill-supervisor", "kill-parent", "kill-both"):
    exercise(case)
