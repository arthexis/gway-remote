"""Disposable offline activation. Full pinned build requires an explicit lab invocation."""
from contextlib import contextmanager, ExitStack, closing
import socket
import fcntl
import hashlib
import importlib.util
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import venv

ROOT = Path(__file__).resolve().parents[2]
REV = "84a8e1411e70e11ba8d5ca2e96d97cad53739832"
RECIPE = "95256a047f57a8d1182a794cec456b67816b19c6"
INPUT = None


LOCK_CHILD = """
import fcntl, socket, sys
with socket.socket(fileno=int(sys.argv[1])) as channel, open(sys.argv[2], "ab") as file:
    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    socket.send_fds(channel, [sys.argv[3].encode()], [file.fileno()])
    channel.settimeout(300)
    channel.recv(1)
"""


@contextmanager
def owner(api, path, request_id, role, *, wrong_pid=False):
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with parent, child:
        parent.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        parent.settimeout(10)
        label = f"arthexis/v1/{request_id}/{role}"
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", LOCK_CHILD,
                               str(child.fileno()), path, label], pass_fds=(child.fileno(),),
                              env={"PATH": "/usr/bin:/bin"}) as proc:
            child.close()
            try:
                with api.borrow(parent, pid=os.getpid() if wrong_pid else proc.pid,
                                uid=os.getuid(), request_id=request_id, role=role) as fd:
                    yield fd
            finally:
                parent.close()
            if proc.wait(timeout=10):
                raise RuntimeError("owner failed")


class Jobs:
    def __init__(self, path):
        self.path = path
        with self.connection() as db:
            db.execute("CREATE TABLE job_admission_gate (reason TEXT)")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=0)) as db, db:
            yield db


def full_build(source, run):
    archive = INPUT / "source.tar.gz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != (
            "53a4dde085fdda9d41fdf732608ba0ab51ff8cdadc9fd3cd40148a24456879dc"):
        raise ValueError("unexpected source archive")
    with tarfile.open(archive) as tar:
        for member in tar:
            if not (member.isfile() or member.isdir()):
                raise ValueError("unsupported source entry")
            tar.extract(member, path=source.parent, filter="data")
    (source.parent / ("arthexis-" + REV)).rename(source)
    env = source / ".venv"
    venv.EnvBuilder(symlinks=False, with_pip=False).create(env)
    alias = env / "lib64"
    if alias.is_symlink() and os.readlink(alias) == "lib":
        alias.unlink()
    python = env / "bin/python"
    if python.is_symlink() or python.read_bytes() != Path(sys._base_executable).read_bytes():
        raise ValueError("wrong interpreter")
    wheels = []
    for line in Path(__file__).with_name("arthexis-lab.sha256").read_text().splitlines():
        digest, name = line.split()
        wheel = INPUT / name
        if wheel.is_symlink() or hashlib.sha256(wheel.read_bytes()).hexdigest() != digest:
            raise ValueError("unexpected wheel")
        wheels.append(wheel)
    run([sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--python", python,
         "install", "--no-index", "--no-cache-dir", "--no-compile", "--no-deps", *wheels])
    run([sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--python", python, "check"])
    for path in (source, *source.rglob("*")):
        if (path.is_symlink() or path.stat().st_uid != os.getuid()
                or not (path.is_dir() or (path.is_file() and path.stat().st_nlink == 1))):
            raise ValueError("unsupported fresh build")
        path.chmod(path.stat().st_mode & 0o755)
    run([python, "-I", "-B", "-c",
         "import django, markdown, yaml, celery, channels, channels_redis, daphne;"
         """import runpy,sys,socket,io,json
bridge = runpy.run_path(sys.argv[1])['bridge']
a,b = socket.socketpair()
with a,b:
    a.settimeout(3)
    b.settimeout(3)
    out = io.BytesIO()
    b.sendall(b'{"id":1}\\n')
    bridge(a, io.BytesIO(b'{"id":1}\\n'), out, revision=sys.argv[2], principal='lab', scope='lab')
    assert json.loads(out.getvalue())['id'] == 1
    with b.makefile('rb') as stream:
        assert json.loads(stream.readline())['revision'] == sys.argv[2]
        assert json.loads(stream.readline())['id'] == 1
""", source / "scripts/drive-provider-bridge.py", REV])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux activation")
class ActivationTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from deploy.abb import arthexis_activation as adapter
            from gway_remote import mcp_deployment_broker as broker
        self.api = adapter
        self.broker = broker
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.uid = os.getuid()
        self.anchor = os.open(self.base, os.O_DIRECTORY | os.O_RDONLY)
        stack.callback(os.close, self.anchor)
        self.rid = secrets.token_hex(16)

    def child(self, parent, name):
        return self.stack.enter_context(self.api.directory(
            parent, name, self.uid, create=True, private=True))[0]

    def test_unsafe_ancestor(self):
        self.base.chmod(0o777)
        with self.assertRaises(ValueError):
            self.child(self.anchor, "never")
        self.assertFalse((self.base / "never").exists())

    def test_provision_rejects_rebound_parent(self):
        pin = self.api.content.Binding("lab", REV, RECIPE, self.rid, "e" * 64)
        (self.base / "private").mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            with self.api.provision(self.anchor, pin, uid=self.uid, ancestors=("private",)) as vault:
                (self.base / "private").rename(self.base / "old")
                self.child(self.anchor, "private")
                vault[-1]()

    def test_key_loss_blocks_reenrollment(self):
        pin = self.api.content.Binding("lab", REV, RECIPE, self.rid, "e" * 64)
        with self.assertRaises(FileNotFoundError):
            with self.api.provision(self.anchor, pin, uid=self.uid) as vault:
                key = self.base / self.rid / "key"
                self.assertEqual(key.stat().st_mode & 0o777, 0o400)
                key.unlink()
                vault[-1]()
        with self.assertRaises(FileExistsError), self.api.provision(self.anchor, pin, uid=self.uid):
            self.fail("key regenerated")

    def test_reject_symlinked_private_root(self):
        pin = self.api.content.Binding("lab", REV, RECIPE, self.rid, "e" * 64)
        self.child(self.anchor, "private")
        (self.base / "alias").symlink_to("private")
        with self.assertRaises(OSError), self.api.provision(
                self.anchor, pin, uid=self.uid, ancestors=("alias",)):
            self.fail("followed a link")
        self.assertFalse(list((self.base / "private").iterdir()))

    def test_wrong_sender(self):
        with self.assertRaises(ValueError), owner(
                self.api, self.base / "lock", self.rid, "deploy", wrong_pid=True):
            self.fail("accepted a different process")

    def test_retained_descriptions_must_be_held_and_ordered(self):
        with ExitStack() as stack:
            first, second = [stack.enter_context((self.base / n).open("a+")) for n in ("one", "two")]
            probe = stack.enter_context((self.base / "one").open("r"))
            with self.assertRaises(ValueError):
                self.api.content.verify_owners([(probe.fileno(), second.fileno())])
            fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.api.content.verify_owners([(probe.fileno(), first.fileno())])
            with (self.base / "one").open() as impostor, self.assertRaises(BlockingIOError):
                self.api.content.verify_owners([(probe.fileno(), impostor.fileno())])
            fcntl.flock(first, fcntl.LOCK_UN)
            with self.assertRaises(ValueError):
                self.api.content.verify_owners([(probe.fileno(), first.fileno())])

    def test_activation(self):
        b = self.broker
        root = self.child(self.anchor, "app")
        releases = self.child(root, "releases")
        locks = self.child(self.anchor, "locks")
        state = self.child(self.anchor, "state")
        vault = self.child(self.anchor, "private")
        self.child(self.anchor, "checkout")
        self.child(self.anchor, "backups")
        self.child(self.anchor, "data")
        for name in ("arthexis-main-reconcile.lock", "ocpp-abb-1-deploy.lock"):
            (self.base / "locks" / name).touch(mode=0o600)
        runner = self.base / "checkout/runner"
        runner.touch(mode=0o700)
        declaration = dict(schema=1, checkout=str(runner.parent), runner=str(runner), revision=REV)
        pin = self.api.content.Binding("lab", REV, RECIPE, self.rid, b._declaration_digest(declaration))
        private = self.stack.enter_context(self.api.provision(self.anchor, pin, uid=self.uid, ancestors=('private',)))
        with self.assertRaises(FileExistsError), self.api.provision(vault, pin, uid=self.uid):
            self.fail("duplicate reservation")
        evidence = self.api.content.Evidence(releases, state, locks, private[0], self.uid, pin, self.uid)
        jobs = Jobs(self.base / "jobs.db")
        session = None
        barrier = self.stack.enter_context(ExitStack())
        spec = importlib.util.spec_from_file_location("activation", ROOT / "deploy/abb/arthexis-activate.py")
        act = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(act)
        act.ROOT = self.base / "app"
        act.DATA = self.base / "data"
        act.DB = act.DATA / "db.sqlite3"
        act.BACKUPS = self.base / "backups"
        source = act.ROOT / "releases" / REV / "source"

        def run(command):
            subprocess.run(command, cwd=source, check=True, timeout=240,
                           env={"PATH": "/usr/bin:/bin", "HOME": str(act.DATA),
                                "ARTHEXIS_DATA_DIR": str(act.DATA), "PYTHONDONTWRITEBYTECODE": "1"})

        def management(target, args):
            self.assertEqual(target, source)
            if INPUT:
                run([source / ".venv/bin/python", "-B", *[
                    x.replace("/var/lib/arthexis/db.sqlite3", str(act.DB)) for x in args]])
            else:
                with closing(sqlite3.connect(act.DB)) as db:
                    db.execute("CREATE TABLE IF NOT EXISTS lab (n INTEGER)")

        def ready(target):
            self.assertEqual(os.readlink(act.ROOT / "current"), str(target))
            act.checked_db(act.DB)
            if INPUT:
                run([source / ".venv/bin/python", "-B", "-c",
                     "import os,django; os.environ['DJANGO_SETTINGS_MODULE']='arthexis.settings'; "
                     "django.setup(); from django.test import Client; "
                     "r=Client().get('/health/',HTTP_HOST='0.0.0.0'); "
                     "assert r.status_code==200 and r.json()=={'status':'ok'}"])

        def invoke(argv, borrowed=None, **options):
            nonlocal session
            self.assertEqual(argv, [str(runner)])
            with ExitStack() as owners:
                pair = [owners.enter_context(owner(self.api, self.base / "locks/arthexis-main-reconcile.lock",
                                                    self.rid, "reconcile"))]
                pair.append(borrowed if borrowed is not None else owners.enter_context(
                    owner(self.api, self.base / "locks/ocpp-abb-1-deploy.lock", self.rid, "deploy")))
                session = barrier.enter_context(self.api.continuous(evidence, root, private, jobs, pair))
                owners.enter_context(session.new_release())
                source.parent.mkdir()
                if INPUT:
                    full_build(source, run)
                else:
                    for path in ("scripts/drive-provider-bridge.py", ".venv/bin/python",
                                 ".venv/lib/python3/site-packages/sample.py"):
                        file = source / path
                        file.parent.mkdir(parents=True, exist_ok=True)
                        file.write_bytes(b"lab")
                        file.chmod(0o755)
                (source.parent / ".complete").write_text(REV + "\n")
                mask = os.umask(0o077)
                try:
                    with patch.object(sys, "argv", ["arthexis-activate.py", REV]), \
                            patch.object(act, "run"), patch.object(act, "ready", ready), \
                            patch.object(act, "run_as_arthexis", management), \
                            patch.object(act.socket, "gethostname", return_value="ocpp-abb-1"), \
                            patch.object(act.os, "geteuid", return_value=0), \
                            patch.object(act.subprocess, "check_output", return_value=""):
                        act.main()
                finally:
                    os.umask(mask)
            return subprocess.CompletedProcess(argv, 0)

        options = dict(state_dir=self.base / "state", resolve=lambda app: declaration)
        real_cleanup = b._cleanup_evidence
        original = b.run
        with patch.object(b, "_require_current_package"), patch.object(b.canary_deploy, "publication_checks"), \
                patch.object(b, "_capture_cgroup", return_value=("lab", "lab", "lab")), \
                patch.object(b.evidence, "installed", side_effect=[None, REV, REV]), \
                patch("gway_remote.health.component_health", return_value=True), \
                patch.object(b, "run", side_effect=lambda *a, **kw: original(*a, invoke=invoke, **kw)), \
                patch.object(b, "_cleanup_evidence", side_effect=[False, True]):
            b.accept("arthexis", self.rid, expected_revision=REV, jobs=jobs, spawn=lambda *a, **k: None, **options)
            if hasattr(self, "vm_worker"):
                with patch.object(b, "_cleanup_evidence", real_cleanup):
                    self.vm_worker(self, invoke, runner, REV)
            else:
                pending = b.worker("arthexis", self.rid, jobs=jobs, **options)
                self.assertTrue(pending["cleanup_pending"])
                self.assertNotEqual(b.request_status("arthexis", self.rid, **options)["state"], "succeeded")
            for path in (self.base / "locks").iterdir():
                with path.open() as probe, self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(b, "_cleanup_evidence", real_cleanup if hasattr(self, "vm_worker")
                              else b._cleanup_evidence):
                receipt = b.request_status("arthexis", self.rid, **options)
            self.assertEqual(receipt["state"], "succeeded")
        publish = self.api.content.publish

        def blocked(fd, name, row):
            if name.endswith(".completion"):
                with self.assertRaises(sqlite3.OperationalError), b._admission(jobs):
                    self.fail("concurrent admission")
                with self.assertRaises(BlockingIOError), b._transition_scope(options["state_dir"]):
                    self.fail("concurrent worker")
            publish(fd, name, row)

        with patch.object(self.api.content, "publish", blocked):
            self.assertEqual(session.finish(), "match")
        self.assertEqual(session.observe(), "match")
        if hasattr(self, "after_confirm"):
            self.after_confirm(self.base, pin)
        act.point(str(source))
        self.assertEqual(session.observe(), "unknown")
        barrier.close()
        for path in (self.base / "locks").iterdir():
            with path.open() as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(session.observe(), "unknown")


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.geteuid() == 0:
        raise SystemExit("run unprivileged with a pinned offline input directory")
    INPUT = Path(sys.argv.pop()).resolve(strict=True)
    unittest.main(verbosity=2)
