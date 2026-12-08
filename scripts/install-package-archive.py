#!/usr/bin/env python3
"""Install the committed GWay Remote Python package using one Git archive.

Executed locally as root by Ansible. Never fetches from the network. Each
content-addressed release is verified before a single symlink pointer switch.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import fcntl
import pwd
import re
import secrets
import time
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tarfile
import tempfile


PACKAGE = "gway_remote"
RELEASES = ".package-releases"
LEGACY = ".gway_remote.legacy-before-archive"
GATE_JOURNAL = ".executor-update.json"


def _archive(source: Path) -> bytes:
    # A committed tree is authoritative; Python caches and ignored files do
    # not enter the package. No dependency on an external tar implementation.
    # Archiving a Git *tree* (HEAD:gway_remote) stamps the tar with the
    # current wall clock, making the digest change on repeated deployments.
    # Use the exact commit instead for reproducible archive timestamps.
    return subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", "HEAD", "--", PACKAGE],
        check=True, capture_output=True, timeout=30,
    ).stdout


def _validate_root(root: Path, expected_uid=0):
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("installation root must be an absolute real directory")
    if not root.is_dir():
        raise ValueError("installation root missing")
    info = root.stat()
    if info.st_uid != expected_uid or info.st_mode & 0o022:
        raise PermissionError("installation root must be root-owned, not writable by other users")


def _unpack(archive: bytes, package_dir: Path):
    paths = set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
        for member in bundle:
            archive_path = PurePosixPath(member.name)
            # A commit archive includes its gway_remote/ directory. Strip
            # only that fixed prefix; reject unexpected or unsafe members.
            if archive_path.parts == (PACKAGE,) and member.isdir():
                continue
            if (archive_path.is_absolute() or len(archive_path.parts) < 2
                    or archive_path.parts[0] != PACKAGE):
                raise ValueError("unsafe archive path")
            path = PurePosixPath(*archive_path.parts[1:])
            if (path.is_absolute() or any(part in ("", ".", "..")
                                          for part in path.parts)):
                raise ValueError("unsafe archive path")
            # Exclude unusual entries (symlinks, device files, hardlinks)
            # rather than following them.
            dest = package_dir.joinpath(*path.parts)
            if member.isdir():
                dest.mkdir(mode=0o755, parents=True, exist_ok=True)
                continue
            if not member.isfile() or str(path) in paths:
                raise ValueError("unsafe archive member")
            paths.add(str(path))
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            source = bundle.extractfile(member)
            if source is None:
                raise ValueError("archive file missing payload")
            with dest.open("xb") as output:
                while chunk := source.read(65536):
                    output.write(chunk)
            dest.chmod(0o644)

    for required in ("__init__.py", "__main__.py", "node_exec_worker.py"):
        if required not in paths:
            raise ValueError("incomplete GWay package: " + required)
    # Fail before switching the live path if packaging introduced broken syntax.
    for name in paths:
        if name.endswith(".py"):
            ast.parse((package_dir / name).read_text(encoding="utf-8"), filename=name)


class ExecutorGate:
    """Root-controlled package transaction, using the selected non-root ledger."""

    def __init__(self, root):
        policy = Path("/etc/gway-remote/executor-identity.json")
        try:
            info = policy.lstat()
        except FileNotFoundError:
            user = "gway-exec"
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise PermissionError("unsafe executor identity policy")
            data = json.loads(policy.read_text())
            if type(data) is not dict or set(data) != {"user"}:
                raise ValueError("invalid executor identity policy")
            user = data["user"]
        if (not isinstance(user, str) or not re.fullmatch("[a-z_][a-z0-9_-]*", user)
                or user == "gway-relay" or pwd.getpwnam(user).pw_uid == 0):
            raise PermissionError("invalid executor account")
        self.user = user
        self.expected_uid = 0
        self.root = root
        self.token = secrets.token_hex(16)
        self.helper = None

    def _run(self, package_parent, code, *args, timeout=15):
        return subprocess.run(
            ["/usr/bin/sudo", "-n", "-H", "-u", self.user,
             "/usr/bin/python3", "-I", "-c",
             "import sys;sys.path.insert(0,sys.argv.pop(1));" + code,
             str(package_parent), *args],
            cwd="/", capture_output=True, text=True, check=True, timeout=timeout,
        ).stdout

    @staticmethod
    def capabilities(helper):
        tree = ast.parse(helper.read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in (
                            "GATE_CAPABILITY_VERSION", "GATE_RUNTIME_BUDGETS"):
                        if target.id in values:
                            raise ValueError("ambiguous gate capability manifest")
                        values[target.id] = ast.literal_eval(node.value)
        if not values:
            return (1, (60,))
        version = values.get("GATE_CAPABILITY_VERSION")
        budgets = values.get("GATE_RUNTIME_BUDGETS")
        if type(version) is not int or version < 2 or budgets != (60,300,900):
            raise ValueError("unsupported gate capability manifest")
        return version, budgets

    def bind(self, candidate, current):
        # Prefer the highest compatible immutable helper; ties retain the
        # installed helper. Never run an older helper merely because it is
        # part of the rollback target.
        choices = []
        for package in (current.resolve(), candidate):
            helper = package / "node_exec_update_gate.py"
            relative = str(package.relative_to(self.root)) if package.is_relative_to(self.root) else ""
            if (re.fullmatch(re.escape(RELEASES) + r"/[0-9a-f]{64}/" + PACKAGE, relative)
                    and helper.is_file() and not helper.is_symlink()):
                version,budgets = self.capabilities(helper)
                choices.append((version,package.parent))
        if not choices:
            raise RuntimeError("no gate-aware immutable helper for activation")
        self.helper = max(choices,key=lambda item:item[0])[1]

    def call(self, operation, *, timeout=15):
        return json.loads(self._run(
            self.helper, "from gway_remote.node_exec_update_gate import main;main()",
            operation, self.token, timeout=timeout))

    @property
    def journal(self):
        return self.root / GATE_JOURNAL

    def _sync_root(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def begin(self, candidate, current):
        if self.journal.exists() or self.journal.is_symlink():
            raise RuntimeError("unfinished executor package transaction; explicit recovery required")
        self.bind(candidate, current)
        if self.call("status")["frozen"]:
            raise RuntimeError("executor admission already frozen; recovery required")
        previous = os.readlink(current) if current.is_symlink() else (
            "legacy" if current.is_dir() else None)
        record = {"token": self.token, "user": self.user,
                  "helper": str(self.helper.relative_to(self.root)),
                  "previous": previous, "target": str(candidate.relative_to(self.root))}
        fd = os.open(self.journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        self._sync_root()
        self.call("freeze")
        self.drain()

    def drain(self):
        started = time.monotonic()
        report = self.call("drain", timeout=15)
        # The ledger is frozen, so the initial maximum cannot increase.
        # Older helpers lack the field; their 60s profile keeps the 100s cap.
        budget = report.get("budget_seconds", 100)
        if type(budget) is not int or budget not in (100, 340, 940):
            raise RuntimeError("invalid executor drain budget; admission remains frozen")
        deadline = started + budget
        while True:
            if report["ready"]:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.25, remaining))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            report = self.call("drain", timeout=min(15, remaining))
        raise RuntimeError("executor drain incomplete; admission remains frozen")

    def verify(self, package):
        actual = self._run(
            self.root, "from gway_remote import node_exec_worker as w;"
                       "w.require_account();print(w.__file__)").strip()
        if Path(actual).resolve() != (package.resolve() / "node_exec_worker.py"):
            raise RuntimeError("installed executor import does not match selected package")

    def thaw(self):
        # Make the selected/restored pointer durable before reopening SQLite.
        self._sync_root()
        self.call("thaw")
        self.journal.unlink()
        self._sync_root()

    def recover(self, expected):
        """Explicit root recovery; never switch a pointer or force a receipt."""
        fd = os.open(self.journal, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != self.expected_uid or info.st_mode & 0o077:
                raise PermissionError("unsafe executor transaction journal")
            record = json.load(stream)
        if (type(record) is not dict or set(record) != {"token", "user", "helper", "previous", "target"}
                or record["user"] != self.user
                or not re.fullmatch("[0-9a-f]{32}", record["token"])):
            raise RuntimeError("invalid executor transaction journal")
        release_pattern = re.escape(RELEASES) + r"/[0-9a-f]{64}/" + PACKAGE
        if (not re.fullmatch(release_pattern, record["target"])
                or (record["previous"] not in ("legacy", None)
                    and not re.fullmatch(release_pattern, record["previous"]))):
            raise RuntimeError("invalid transaction release")
        helper = record["helper"]
        if not re.fullmatch(re.escape(RELEASES) + r"/[0-9a-f]{64}", helper):
            raise RuntimeError("invalid immutable transaction helper")
        self.helper = self.root / helper
        self.token = record["token"]
        current = self.root / PACKAGE
        actual = os.readlink(current) if current.is_symlink() else (
            "legacy" if current.is_dir() else None)
        if (actual not in (record["previous"], record["target"])
                or actual is None or actual != expected):
            raise RuntimeError("current release is not the explicitly selected journal release")
        self.verify(current)
        pending = self.root / ".gway_remote.next"
        if pending.exists() or pending.is_symlink():
            if not pending.is_symlink() or os.readlink(pending) not in (record["previous"], record["target"]):
                raise RuntimeError("unrecognized pending package pointer")
            pending.unlink()
        # A crash after thaw but before journal removal is safe; no further
        # change to admission is needed. Otherwise verify token and drain.
        if self.call("status")["frozen"]:
            self.drain()
            self.verify(current)
            self.thaw()
        else:
            self.journal.unlink()
            self._sync_root()


def stage_slot_candidate(source: Path,root: Path):
    """Build a physical-slot node package without changing the installed alias.

    Existing archive/legacy roots require explicit migration. The new
    physical slot engine is not yet wired to the executor's live gates.
    """
    import importlib.util
    spec=importlib.util.spec_from_file_location("release_slots",Path(__file__).with_name("release_slots.py"))
    slots=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(slots)
    root=Path(root)
    if any(os.path.lexists(root/name) for name in (GATE_JOURNAL,".executor-identity-transition.json",".slot-adoption.json")) or (any(os.path.lexists(root/name) for name in (RELEASES,LEGACY)) and not (root/"current/.slot-manifest.json").is_file()):
        raise RuntimeError("legacy node package requires separately authorized migration")
    alias=root/PACKAGE
    if os.path.lexists(alias) and (not alias.is_symlink() or os.readlink(alias)!="current/"+PACKAGE):
        raise RuntimeError("unmanaged existing package alias")
    # Archive the exact resolved commit; avoid a concurrent HEAD change
    # between recording the revision and extracting the package.
    revision=subprocess.check_output(["git","-C",str(source),"rev-parse","--verify","HEAD^{commit}"],text=True).strip()
    archive=subprocess.run(["git","-C",str(source),"archive","--format=tar",revision,"--",PACKAGE],
                           check=True,capture_output=True,timeout=30).stdout
    def builder(target):
        package=target/PACKAGE
        package.mkdir(mode=0o755)
        _unpack(archive,package)
    return slots.Slots(root).stage(revision,builder)


def install(source: Path, root: Path, *, before_activate=None, expected_uid=0, gate=None):
    _validate_root(root, expected_uid=expected_uid)
    if any(os.path.lexists(root/name) for name in (".slot-staging",".slot-build",".slot-transition.json",".slot-transition.lock",".slot-maintenance.json",".slot-adoption.json",".slot-control")) or any(
            os.path.lexists(root/name/".slot-manifest.json") for name in ("current","previous")):
        raise RuntimeError("physical slot layout requires slot-aware activation")
    archive = _archive(source)
    digest = hashlib.sha256(archive).hexdigest()
    releases = root / RELEASES
    if releases.is_symlink():
        raise ValueError("release directory must not be a symlink")
    releases.mkdir(mode=0o755, exist_ok=True)
    if releases.stat().st_uid != expected_uid or releases.stat().st_mode & 0o022:
        raise PermissionError("unsafe release directory")

    def ensure_traversable_release(target):
        # Both the release root and package directory must be traversable.
        # umask 077 can also make explicitly requested mkdir(0755) private.
        repaired = False
        for folder in (target, target / PACKAGE):
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid:
                raise PermissionError("unsafe existing package release")
            if info.st_mode & 0o022:
                raise PermissionError("package release must not be group/world writable")
            if stat.S_IMODE(info.st_mode) != 0o755:
                folder.chmod(0o755)
                repaired = True
        return repaired

    relative = f"{RELEASES}/{digest}/{PACKAGE}"
    current = root / PACKAGE
    if current.is_symlink() and os.readlink(current) == relative:
        target = releases / digest
        repaired = ensure_traversable_release(target)
        if not (root / relative / "__main__.py").is_file():
            raise ValueError("live release is missing its package")
        if gate is not None:
            if gate.journal.exists() or gate.journal.is_symlink():
                raise RuntimeError("unfinished executor package transaction; explicit recovery required")
            gate.bind(target / PACKAGE, current)
            if gate.call("status")["frozen"]:
                raise RuntimeError("executor admission frozen; recovery required")
            gate.verify(current)
        return {"changed": repaired, "sha256": digest}

    if current.is_symlink() and not re.fullmatch(
            re.escape(RELEASES) + r"/[0-9a-f]{64}/" + PACKAGE, os.readlink(current)):
        raise ValueError("unmanaged package symlink")
    if current.exists() and not (current.is_dir() or current.is_symlink()):
        raise ValueError("unsafe existing package")
    target = releases / digest
    if target.is_symlink():
        raise ValueError("release target is a symlink")
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=releases) as temp:
            stage = Path(temp)
            package_dir = stage / PACKAGE
            package_dir.mkdir(mode=0o755)
            _unpack(archive, package_dir)
            # Validate while private; publish traversable only once complete.
            package_dir.chmod(0o755)
            stage.chmod(0o755)
            os.rename(stage, target)
    ensure_traversable_release(target)
    if not (target / PACKAGE / "__main__.py").is_file():
        raise ValueError("existing release is incomplete")

    if before_activate is not None:
        before_activate()  # test seam: no live path may change on a stage failure

    pending = root / ".gway_remote.next"
    if pending.exists() or pending.is_symlink():
        raise ValueError("stale pending symlink; refusing to overwrite")
    previous = os.readlink(current) if current.is_symlink() else None
    if gate is not None:
        gate.begin(target / PACKAGE, current)
    legacy = root / LEGACY
    moved_legacy = False
    switched = False
    try:
        pending.symlink_to(relative)
        if current.exists() and not current.is_symlink():
            if legacy.exists() or legacy.is_symlink():
                raise ValueError("legacy package backup already exists")
            current.rename(legacy)
            moved_legacy = True
        os.replace(pending, current)  # atomic on all symlink-based deployments
        switched = True
        if gate is not None:
            gate.verify(target / PACKAGE)
    except Exception:
        pending.unlink(missing_ok=True)
        # Restore and verify the previous package while admissions remain
        # closed. Any failure leaves the durable SQLite barrier intact.
        if switched and previous is not None:
            pending.symlink_to(previous)
            os.replace(pending, current)
        elif moved_legacy:
            if switched:
                current.unlink()
            legacy.rename(current)
        elif switched:
            current.unlink()
        if gate is not None and current.exists():
            gate.verify(current)
            gate.thaw()
        raise
    if gate is not None:
        gate.thaw()
    return {"changed": True, "sha256": digest}


def main():
    # Explicit maintenance uses the same installer entrypoint but the
    # independent root-owned physical-slot transaction coordinator.
    import sys
    if sys.argv[1:2]==["--slot-maintenance"]:
        script=Path(__file__).with_name("slot-maintenance.py")
        os.execv(sys.executable,[sys.executable,str(script),"--kind","node",*sys.argv[2:]])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--guard-executor", action="store_true")
    parser.add_argument("--stage-two-slots",action="store_true",help="Stage only in a separate physical-slot root")
    parser.add_argument("--recover-executor", metavar="EXPECTED_RELATIVE_RELEASE")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("root is required for package installation")
    _validate_root(args.root)
    if args.stage_two_slots:
        if args.guard_executor or args.recover_executor or args.source is None or args.root==Path("/opt/gway-remote"):
            parser.error("two-slot staging requires an explicit separate root and source; no activation")
        print(json.dumps(stage_slot_candidate(args.source,args.root),sort_keys=True))
        return
    # Serialize root package transitions, including direct installer calls.
    fd = os.open(args.root / ".package-install.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError("unsafe package transaction lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity_journal = args.root / ".executor-identity-transition.json"
        if os.path.lexists(identity_journal):
            fd_identity = os.open(identity_journal,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd_identity) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size > 4096:
                    raise PermissionError("unsafe identity transition journal")
                identity = json.load(stream)
            if type(identity) is not dict or identity.get("phase") not in ("complete","rolled_back"):
                raise RuntimeError("unfinished identity transition; explicit recovery required")
        policy = Path("/etc/gway-remote/executor-identity.json")
        guarded = args.guard_executor or policy.exists() or policy.is_symlink() or (
            args.root / GATE_JOURNAL).exists()
        if args.recover_executor is not None:
            if args.source is not None:
                parser.error("recovery does not install a source")
            ExecutorGate(args.root).recover(args.recover_executor)
            print(json.dumps({"recovered": True}))
        else:
            if args.source is None:
                parser.error("--source required for installation")
            # Existing managed installs must not accumulate another
            # content-addressed release. Keep same-digest convergence and
            # explicit legacy journal recovery; upgrades require adoption.
            current=args.root/PACKAGE
            if os.path.lexists(current):
                expected=f"{RELEASES}/{hashlib.sha256(_archive(args.source)).hexdigest()}/{PACKAGE}"
                if not current.is_symlink() or os.readlink(current)!=expected:
                    raise RuntimeError("existing package upgrade requires physical-slot maintenance")
            gate = ExecutorGate(args.root) if guarded else None
            print(json.dumps(install(args.source, args.root, gate=gate), sort_keys=True))
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
