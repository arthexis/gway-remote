"""Only inside a networkless, disposable systemd VM. Never install this helper."""
import json
import signal
import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch


def worker(base, rid, revision):
    from gway_remote import mcp_deployment_broker as b
    from tests.deployment.test_arthexis_activation import Jobs

    jobs = Jobs.__new__(Jobs)
    jobs.path = base / "jobs.db"
    declaration = dict(schema=1, checkout=str(base / "checkout"),
                       runner=str(base / "checkout/runner"), revision=revision)

    def invoke(argv, **kwargs):
        with socket.socket(fileno=0) as channel, (base / "locks/ocpp-abb-1-deploy.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            channel.settimeout(60)
            socket.send_fds(channel, [f"arthexis/v1/{rid}/deploy".encode()], [lock.fileno()])
            if channel.recv(8) != b"done":
                raise RuntimeError("supervisor lost")
        return subprocess.CompletedProcess(argv, 0)

    original = b.run
    with patch.object(b, "_require_current_package"), patch.object(b.canary_deploy, "publication_checks"), \
            patch.object(b.evidence, "installed", side_effect=[None, revision, revision]), \
            patch("gway_remote.health.component_health", return_value=True), \
            patch.object(b, "run", side_effect=lambda *a, **kw: original(*a, invoke=invoke, **kw)):
        result = b.worker("arthexis", rid, state_dir=base / "state", resolve=lambda app: declaration, jobs=jobs)
        if not result.get("cleanup_pending"):
            raise RuntimeError("missing cleanup")


def supervise(test, invoke, runner, revision):
    b = test.broker
    unit = b.unit_name(b._cleanup_id(test.rid))
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with parent, child:
        parent.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        parent.settimeout(40)
        scope = ["--user"] if os.getuid() else []
        cmd = ["systemd-run", *scope, "--wait", "--pipe", "--collect", "--unit=" + unit,
               "-p", "DefaultDependencies=no", "-p", "KillMode=control-group",
               "-p", "RuntimeMaxSec=100", "/usr/bin/python3", "-IB", str(Path(__file__).resolve()),
               str(test.base), test.rid, revision]
        with subprocess.Popen(cmd, stdin=child) as proc:
            child.close()
            try:
                import select
                test.assertTrue(select.select([parent], [], [], 40)[0])
                pid = int(subprocess.check_output(["systemctl", *scope, "show", unit, "-p", "MainPID", "--value"]))
                with test.api.borrow(parent, pid=pid, uid=os.getuid(), request_id=test.rid, role="deploy") as fd:
                    pending = b._read_pending(test.base / "state", "arthexis")
                    binding = pending["binding"]
                    test.assertFalse(b._cleanup_evidence(b._cleanup_id(test.rid), binding))
                    invoke([str(runner)], borrowed=fd)
                    parent.sendall(b"done")
            finally:
                parent.close()
            test.assertEqual(proc.wait(timeout=40), 0)
        test.assertTrue(b._cleanup_evidence(b._cleanup_id(test.rid), binding))
        print("VM worker gone, kernel cleanup verified", unit, flush=True)


def crash(base, pin):
    with Path(sys.argv[2]).open("x") as stream:
        json.dump([str(base), vars(pin)], stream)
    os.kill(os.getpid(), signal.SIGKILL)


def restarted():
    from deploy.abb import arthexis_activation as api
    from contextlib import ExitStack

    raw, fields = json.loads(Path(sys.argv[2]).read_text())
    base = Path(raw)
    pin = api.content.Binding(**fields)
    with ExitStack() as stack:
        def directory(path):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            return fd

        private = base / "private" / pin.request_id
        if not (private / "journal" / (pin.request_id + ".completion")).is_file():
            raise RuntimeError("missing journal")
        for path in (base / "locks").iterdir():
            with path.open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        evidence = api.content.Evidence(directory(base / "app/releases"), directory(base / "state"),
                                        directory(base / "locks"), directory(private / "content"), os.getuid(), pin, os.getuid())
        if evidence.observe() != "unknown":
            raise RuntimeError("recovered without live witness")
        try:
            stack.enter_context(api.provision(directory(base / "private"), pin, uid=os.getuid()))
        except FileExistsError:
            print("VM RESTART QUARANTINED", flush=True)
        else:
            raise RuntimeError("re-enrollment succeeded")


if __name__ == "__main__":
    if not Path("/run/isolated-arthexis-vm").is_file():
        raise SystemExit("disposable VM only")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    if len(sys.argv) == 4:
        worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    elif sys.argv[1:2] == ["restart"]:
        restarted()
    else:
        from tests.deployment.test_arthexis_activation import ActivationTests
        ActivationTests("test_wrong_sender").debug()
        ActivationTests("test_retained_descriptions_must_be_held_and_ordered").debug()
        case = ActivationTests("test_activation")
        case.vm_worker = supervise
        if sys.argv[1:2] == ["crash"]:
            case.after_confirm = crash
        case.debug()
        script = [sys.executable, "-IB", str(Path(__file__).resolve())]
        with tempfile.TemporaryDirectory() as tmp:
            marker = str(Path(tmp) / "restart.json")
            if subprocess.run([*script, "crash", marker], timeout=90).returncode != -signal.SIGKILL:
                raise RuntimeError("supervisor interruption missing")
            subprocess.run([*script, "restart", marker], check=True, timeout=30)
        print("VM BARRIER PASS", flush=True)
