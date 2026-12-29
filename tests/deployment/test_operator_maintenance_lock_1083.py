"""Test actual shell admission with only disposable executables and state."""
import fcntl
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def fixture_checkout(home):
    """Relocate canonical home only in copies of the reviewed entry points."""
    checkout = home / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(ROOT / "deploy.sh", checkout / "deploy.sh")
    package = checkout / "gway_remote"
    package.mkdir()
    for name in ("__init__.py", "deploy_entrypoint.py", "controller_release.py",
                 "node_exec_identity.py", "release_artifacts.py"):
        shutil.copyfile(ROOT / "gway_remote" / name, package / name)
    shutil.copyfile(ROOT / "scripts/deploy-backend-local.sh", scripts / "deploy-backend-local.sh")
    text = (ROOT / "scripts/operator-deploy-lock.sh").read_text()
    text = text.replace("operator_home=$(/usr/bin/python3 -c 'import os,pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')",
                        "operator_home=$HOME")
    (scripts / "operator-deploy-lock.sh").write_text(text)
    return checkout


class OperatorDeploymentAdmissionTests(unittest.TestCase):
    def test_all_paths_block_on_existing_operator_lock(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            checkout = fixture_checkout(home)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            state = home / ".local/state/gway-remote"
            state.mkdir(parents=True, mode=0o700)
            lock = state / "deploy.lock"
            lock.touch(mode=0o600)
            marker = home / "unexpected-effects"
            ansible = bin_dir / "ansible-playbook"
            ansible.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo "ansible-playbook [core 2.19.0]"; exit 0; fi\ntouch "$EFFECTS_MARKER"; exit 97\n')
            ansible.chmod(0o700)
            env = {**os.environ, "HOME":str(home), "PATH":str(bin_dir)+":"+os.environ["PATH"],
                   "EFFECTS_MARKER":str(marker)}
            with lock.open("r+") as stream:
                inode = os.fstat(stream.fileno()).st_ino
                fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
                for args in ([], ["--stage-release"], ["--check"]):
                    with self.subTest(args=args):
                        p = subprocess.run(["sh",str(checkout/"deploy.sh"),*args],
                            env=env,capture_output=True,text=True,timeout=10)
                        self.assertEqual(p.returncode,3,p.stderr)
                        self.assertIn("already running",p.stderr)
                        self.assertFalse(marker.exists())
                self.assertEqual(lock.stat().st_ino,inode)
            self.assertFalse(marker.exists())

    def test_managed_wrapper_defers_before_any_effect(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            checkout = fixture_checkout(home)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            state = home / ".local/state/gway-remote"
            state.mkdir(parents=True, mode=0o700)
            lock = state / "deploy.lock"
            lock.touch(mode=0o600)
            marker = home / "unexpected-effects"
            for name in ("python3", "sudo", "ansible-playbook"):
                fake = bin_dir / name
                fake.write_text('#!/bin/sh\ntouch "$EFFECTS_MARKER"; exit 97\n')
                fake.chmod(0o700)
            env = {**os.environ, "HOME": str(home), "PATH": str(bin_dir)+":"+os.environ["PATH"],
                   "EFFECTS_MARKER": str(marker)}
            with lock.open("r+") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(["bash", "scripts/deploy-backend-local.sh"], cwd=checkout,
                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("already running", result.stderr)
                self.assertFalse(marker.exists())

    def test_nested_shell_requires_original_descriptor(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            checkout = fixture_checkout(home)
            state = home / ".local/state/gway-remote"
            state.mkdir(parents=True, mode=0o700)
            lock = state / "deploy.lock"
            lock.touch(mode=0o600)
            other = home / "other.lock"
            other.touch(mode=0o600)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            marker = home / "effects"
            ansible = bin_dir / "ansible-playbook"
            ansible.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo "ansible-playbook [core 2.19.0]"; exit 0; fi\ntouch "$EFFECTS_MARKER"; exit 0\n')
            ansible.chmod(0o700)
            env = {**os.environ, "HOME": str(home), "PATH": str(bin_dir)+":"+os.environ["PATH"],
                   "EFFECTS_MARKER": str(marker), "GWAY_REMOTE_DEPLOY_LOCK_INHERITED": "1"}
            with lock.open("r+") as held, other.open("r+") as forged:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for stream, expected in ((forged, 2), (held, 0)):
                    # CI may already have many descriptors open. Dash's
                    # redirection syntax is limited to low fd numbers; use
                    # an actual dup2 in a fixture subprocess, as the
                    # managed path itself always passes fixed fd 9.
                    high_fd = fcntl.fcntl(stream.fileno(), fcntl.F_DUPFD_CLOEXEC, 32)
                    try:
                        result = subprocess.run([sys.executable, "-c",
                            "import os,sys; os.dup2(int(sys.argv[1]),9,inheritable=True); "
                            "os.execv('/bin/sh',['sh',sys.argv[2],'--stage-release'])",
                            str(high_fd), str(checkout/"deploy.sh")],
                            env=env, pass_fds=(high_fd,), capture_output=True, text=True, timeout=10)
                    finally:
                        os.close(high_fd)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertEqual(marker.exists(), expected == 0)
                with lock.open("r+") as another, self.assertRaises(BlockingIOError):
                    fcntl.flock(another, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_managed_wrapper_retains_lock_during_success_failure_and_convergence(self):
        if os.geteuid() == 0:
            self.skipTest("operator entrypoint requires non-root")
        # Run the actual wrapper and its actual transaction module. Replace
        # external commands, token/health and receipt effects in a disposable
        # interpreter; each observes a separate open of the real held lock.
        shim = r"""
import fcntl, os, pathlib, shutil, subprocess, sys
from unittest.mock import patch
from gway_remote import deployment, controller_release
root = pathlib.Path(os.environ["HOME"])
lock = root / ".local/state/gway-remote/deploy.lock"
exe = root / "fixture-cli"
exe.write_bytes(b"previous")
events = root / "events"
def observe(label):
    with lock.open("r+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise AssertionError("lock not held during " + label)
    info = lock.stat()
    assert (info.st_dev, info.st_ino) == (os.fstat(9).st_dev, os.fstat(9).st_ino)
    with events.open("a") as stream:
        stream.write(label + "\n")
def run(args, **kwargs):
    assert kwargs.get("pass_fds") == (9,)
    args = list(args)
    if args[:3] == ["sudo", "-n", "cp"]:
        observe("backup")
        shutil.copy2(args[-2], args[-1])
    elif args[:3] == ["sudo", "-n", "install"]:
        observe("rollback")
        shutil.copy2(args[-2], args[-1])
    elif args[:3] == ["sudo", "-n", "chown"]:
        observe("chown")
    elif args[0] == "systemctl":
        observe(args[2])
    elif args[:2] == ["sh", "deploy.sh"]:
        observe("install")
        assert kwargs["env"]["GWAY_REMOTE_DEPLOY_LOCK_INHERITED"] == "1"
        exe.write_bytes(b"updated")
        if os.environ["FIXTURE_FAIL"] == "1":
            raise subprocess.CalledProcessError(97, args)
    elif args[:2] == ["/usr/local/bin/gway-remote", "status"]:
        observe("cli-health")
        return subprocess.CompletedProcess(args, 0, stdout='{"schema":"gway-remote/status/v1"}')
    elif args[0] == "ansible-playbook":
        observe("mcp-converge")
    else:
        raise AssertionError(args)
    return subprocess.CompletedProcess(args, 0)
real_deploy = deployment.deploy
def wrapped(**kw):
    return real_deploy(**kw, executable=exe, runtime=root, backup_dir=root,
        probe=lambda _: observe("health"), notify=lambda event: observe(event))
deployment.deploy = wrapped
deployment.local_api_token = lambda: (observe("token"), "fixture")[1]
controller_release.verified_noop = lambda *a: False
controller_release.record_verified_deployment = lambda *a, **k: observe("receipt")
with patch.object(pathlib.Path, "is_socket", return_value=True), patch.object(subprocess, "run", side_effect=run):
    exec(compile(sys.stdin.read(), "managed-wrapper", "exec"), {"__name__": "__main__"})
"""
        for failed in ("0", "1"):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                checkout = fixture_checkout(home)
                bin_dir = home / "bin"
                bin_dir.mkdir()
                python = bin_dir / "python3"
                python.write_text("#!" + sys.executable + "\n" + shim)
                python.chmod(0o700)
                for name in ("sudo", "ansible-playbook"):
                    fake = bin_dir / name
                    fake.write_text("#!/bin/sh\nexit 97\n")
                    fake.chmod(0o700)
                env = {**os.environ, "HOME": str(home), "PATH": str(bin_dir)+":"+os.environ["PATH"],
                       "PYTHONPATH": str(ROOT), "GITHUB_SHA": "a"*40, "FIXTURE_FAIL": failed,
                       "REQUESTED_MODE": "deploy", "LOCAL_DEPLOY": "true", "WATCHTOWER_DEPLOY": "true",
                       "GWAY_REMOTE_SKIP_MCP": "1"}
                result = subprocess.run(["bash", "scripts/deploy-backend-local.sh"], cwd=checkout,
                        env=env, capture_output=True, text=True, timeout=20)
                events = (home/"events").read_text().splitlines()
                self.assertIn("install", events)
                self.assertIn("restart", events)
                self.assertIn("health", events)
                if failed == "1":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("rollback", events)
                    self.assertNotIn("receipt", events)
                    self.assertNotIn("mcp-converge", events)
                    self.assertEqual((home/"fixture-cli").read_bytes(), b"previous")
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("receipt", events)
                    self.assertEqual(events.count("mcp-converge"), 1)
                    self.assertLess(events.index("health"), events.index("cli-health"))
                    self.assertLess(events.index("cli-health"), events.index("mcp-converge"))
                    self.assertNotIn("rollback", events)
                with (home/".local/state/gway-remote/deploy.lock").open("r+") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


if __name__ == "__main__":
    unittest.main()
