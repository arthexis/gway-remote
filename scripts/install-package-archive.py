#!/usr/bin/env python3
"""Install the committed GWay Remote Python package using one Git archive.

Executed locally as root by Ansible. Never fetches from the network. Each
content-addressed release is verified before a single symlink pointer switch.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ast
import fcntl
import pwd
import re
import secrets
import time
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import sys

# The installer is executed from the reviewed source checkout, including under -I.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gway_remote import release_artifacts as artifacts
from gway_remote.node_exec_identity import required_selected_user


PACKAGE = "gway_remote"
RELEASES = ".package-releases"
LEGACY = ".gway_remote.legacy-before-archive"
GATE_JOURNAL = ".executor-update.json"


def _validate_root(root: Path, expected_uid=0):
    if not root.is_absolute() or root.is_symlink():
        raise ValueError("installation root must be an absolute real directory")
    if not root.is_dir():
        raise ValueError("installation root missing")
    info = root.stat()
    if info.st_uid != expected_uid or info.st_mode & 0o022:
        raise PermissionError("installation root must be root-owned, not writable by other users")


def _unpack(files, package_dir: Path):
    for required in ("__init__.py", "__main__.py", "node_exec_worker.py"):
        if PACKAGE + "/" + required not in files:
            raise ValueError("incomplete GWay package: " + required)
    for name, payload in files.items():
        if name.endswith(".py"):
            ast.parse(payload.decode("utf-8"), filename=name)
        dest = package_dir / name.removeprefix(PACKAGE + "/")
        dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        with dest.open("xb") as output:
            output.write(payload)
        dest.chmod(0o644)


def verify_release_source(target, files, metadata, expected_uid):
    if artifacts.package_files(target / PACKAGE, uid=expected_uid) != files:
        raise ValueError("existing immutable receiver differs from committed source")
    marker = target / artifacts.SOURCE_MANIFEST
    if os.path.lexists(marker):
        if artifacts.protected_file(marker, expected_uid) != metadata:
            raise ValueError("immutable receiver source manifest mismatch")
        return False
    # Backfill metadata only after exact source verification. No original
    # package file or pointer is modified. Publish atomically under the
    # existing package installation lock.
    with tempfile.TemporaryDirectory(prefix=".metadata-", dir=target) as temp:
        pending = Path(temp) / artifacts.SOURCE_MANIFEST
        pending.write_bytes(metadata)
        pending.chmod(0o644)
        os.link(pending, marker)
    return True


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

    def package_capability(self, package):
        helper = package / "node_exec_update_gate.py"
        if not helper.is_file() or helper.is_symlink():
            return 1
        return self.capabilities(helper)[0]

    def check_profile_history(self, *packages):
        version = self.package_capability(self.helper / PACKAGE)
        compatible = all(self.package_capability(p.resolve()) >= 2 for p in packages)
        if version == 1:
            # Neither selected immutable helper understands profiles.
            return
        if version == 2:
            # Version 2 already provides an owned-fence identity snapshot.
            # Preserve legacy downgrade for empty profile history without
            # assuming that its drain certifies profile compatibility.
            report = json.loads(self._run(self.helper,
                "from gway_remote.node_exec_worker import Jobs,require_account;"
                "require_account();import json;print(json.dumps(Jobs().identity_transition_status(sys.argv[1])))",
                self.token))
            count = report.get("profile_bindings")
            if type(count) is not int or count < 0:
                raise RuntimeError("invalid profile transition evidence")
            if count:
                raise RuntimeError("retained profile history requires capability 3")
            return
        report = self.call("profile-status")
        count = report.get("profile_bindings")
        unresolved = report.get("unresolved_profile_bindings")
        if (type(count) is not int or type(unresolved) is not int
                or not 0 <= unresolved <= count):
            raise RuntimeError("invalid profile transition evidence")
        if version >= 4:
            enlarged = report.get("memory_profile_bindings")
            if type(enlarged) is not int or not 0 <= enlarged <= count:
                raise RuntimeError("invalid memory transition evidence")
            if enlarged and any(self.package_capability(p.resolve()) < 4 for p in packages):
                raise RuntimeError("retained memory profile history prevents incompatible transition")
        if unresolved or (count and not compatible):
            raise RuntimeError("retained profile history prevents incompatible transition")

    def call(self, operation, *, timeout=15):
        try:
            return json.loads(self._run(
                self.helper, "from gway_remote.node_exec_update_gate import main;main()",
                operation, self.token, timeout=timeout))
        except subprocess.CalledProcessError as exc:
            # Never include argv (transaction token) or arbitrary helper stderr.
            # Report only an allowlisted exception category and operation.
            last = (exc.stderr or "").strip().splitlines()
            kind = last[-1].split(":", 1)[0] if last else ""
            if kind not in {"FileNotFoundError", "PermissionError", "ModuleNotFoundError",
                            "ImportError", "RuntimeError", "ValueError",
                            "sqlite3.OperationalError", "sqlite3.DatabaseError"}:
                kind = "helper_error"
            raise RuntimeError(f"executor package gate {operation}: {kind} (exit {exc.returncode})") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"executor package gate {operation}: helper_timeout") from None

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
        refuse_self_drain()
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
        self.check_profile_history(candidate, current)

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
            self.check_profile_history(current)
            self.verify(current)
            self.thaw()
        else:
            self.journal.unlink()
            self._sync_root()


def refuse_self_drain():
    """An executor job cannot drain the unit that owns its transaction."""
    membership = Path("/proc/self/cgroup").read_text()
    if not membership.strip() or re.search(r"/gway-exec-[0-9a-f]{32}\.service(?:/|$)", membership, re.M):
        raise RuntimeError("executor drain requires independent maintenance")


def live_package_epoch(package):
    """Inspect an immutable release's literal compatibility declaration."""
    marker = package / "__init__.py"
    if not marker.is_file() or marker.is_symlink():
        return None
    tree = ast.parse(marker.read_text(encoding="utf-8"))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and any(
                  isinstance(t, ast.Name) and t.id == "LIVE_PACKAGE_COMPATIBILITY"
                  for t in node.targets)]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not int or values[0] < 1:
        raise ValueError("invalid live package compatibility epoch")
    return values[0]


def install(source: Path, root: Path, *, before_activate=None, expected_uid=0, gate=None,
            maintenance_transition=False, live_update=None, expected_artifact=None):
    _validate_root(root, expected_uid=expected_uid)
    revision, archive = artifacts.committed_archive(source)
    digest = artifacts.sha256(archive)
    if expected_artifact is not None and (revision, digest) != expected_artifact:
        raise RuntimeError("maintenance source changed before staging")
    if live_update is not None:
        node, expected_revision, expected_digest, observed_digest = live_update
        if (gate is None or maintenance_transition or node != os.uname().nodename
                or not re.fullmatch(r"gway-[0-9]{3}", node)
                or revision != expected_revision or digest != expected_digest
                or not artifacts.DIGEST.fullmatch(observed_digest)):
            raise ValueError("live receiver target or artifact mismatch")
        active = root / PACKAGE
        previous_path = f"{RELEASES}/{observed_digest}/{PACKAGE}"
        selected_path = f"{RELEASES}/{digest}/{PACKAGE}"
        if not active.is_symlink() or os.readlink(active) not in (previous_path, selected_path):
            raise RuntimeError("live receiver changed since inspection")
    files = artifacts.archive_files(archive)
    metadata = artifacts.manifest_bytes(revision, files, archive_digest=digest)
    releases = root / RELEASES
    if releases.is_symlink():
        raise ValueError("release directory must not be a symlink")
    releases.mkdir(mode=0o755, exist_ok=True)
    def ensure_traversable_directory(folder):
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid:
            raise PermissionError("unsafe existing package release")
        if info.st_mode & 0o022:
            raise PermissionError("package release must not be group/world writable")
        if stat.S_IMODE(info.st_mode) != 0o755:
            folder.chmod(0o755)
            return True
        return False

    # mkdir's requested mode is masked by the bootstrap's umask 077.
    # Validate ownership and writability before repairing traversal.
    root_repaired = ensure_traversable_directory(releases)

    def ensure_traversable_release(target):
        repaired = ensure_traversable_directory(target)
        package = target / PACKAGE
        repaired = ensure_traversable_directory(package) or repaired
        # All published package subdirectories must be traversable as well.
        # Never follow symlinks or make writable directories trusted.
        for folder, dirs, _ in os.walk(package, followlinks=False):
            for name in dirs:
                repaired = ensure_traversable_directory(Path(folder) / name) or repaired
        return repaired

    relative = f"{RELEASES}/{digest}/{PACKAGE}"
    current = root / PACKAGE
    if current.is_symlink() and os.readlink(current) == relative:
        target = releases / digest
        repaired = ensure_traversable_release(target) or root_repaired
        repaired = verify_release_source(target, files, metadata, expected_uid) or repaired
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
            _unpack(files, package_dir)
            verify_release_source(stage, files, metadata, expected_uid)
            # Validate while private; publish traversable only once complete.
            package_dir.chmod(0o755)
            stage.chmod(0o755)
            os.rename(stage, target)
    ensure_traversable_release(target)
    verify_release_source(target, files, metadata, expected_uid)

    if before_activate is not None:
        before_activate()  # test seam: no live path may change on a stage failure

    pending = root / ".gway_remote.next"
    if pending.exists() or pending.is_symlink():
        raise ValueError("stale pending symlink; refusing to overwrite")
    previous = os.readlink(current) if current.is_symlink() else None
    frozen_transition = False
    if gate is not None:
        if gate.journal.exists() or gate.journal.is_symlink():
            raise RuntimeError("unfinished executor package transaction; explicit recovery required")
        old_epoch = live_package_epoch(current.resolve()) if current.is_symlink() else None
        new_epoch = live_package_epoch(target / PACKAGE)
        if old_epoch is not None and old_epoch == new_epoch:
            # Compatible writers share the existing SQLite transactions;
            # running workers retain their immutable package directories.
            # Do not acquire a freeze, drain jobs or create a gate journal.
            gate.bind(target / PACKAGE, current)
            if gate.call("status")["frozen"]:
                raise RuntimeError("executor admission frozen; recovery required")
        else:
            if live_update is not None:
                raise RuntimeError("live receiver requires matching compatibility epochs")
            memory_adoption = (old_epoch == 1 and new_epoch == 2
                               and gate.package_capability(current.resolve()) == 3
                               and gate.package_capability(target / PACKAGE) == 4)
            if current.exists() and not maintenance_transition and not memory_adoption:
                raise RuntimeError("incompatible package requires explicit maintenance transition")
            gate.begin(target / PACKAGE, current)
            frozen_transition = True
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
            if frozen_transition:
                gate.thaw()
            elif live_update is not None:
                gate._sync_root()
        raise
    if frozen_transition:
        gate.thaw()
    elif gate is not None:
        gate._sync_root()
    return {"changed": True, "sha256": digest}


@contextmanager
def package_installation_lock(root, *, expected_uid=0, existing_only=False):
    """Hold the existing package install lock for its full effect lifetime.

    Ordinary installation may create the canonical lock. A future authorized
    maintenance supervisor must use existing_only, and acquire this lock
    before the existing executor ledger gate, without changing permissions.
    This helper is not a backup entrypoint or node-wide admission authority.
    """
    _validate_root(root, expected_uid)
    if os.geteuid() != expected_uid:
        raise PermissionError("package lock owner identity required")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        if not existing_only:
            flags |= os.O_CREAT
        fd = os.open(".package-install.lock", flags, 0o600, dir_fd=directory)
        def validate():
            info = os.fstat(fd)
            named = os.stat(".package-install.lock", dir_fd=directory, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                    or info.st_mode & 0o077 or info.st_nlink != 1
                    or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
                raise PermissionError("unsafe package transaction lock")
        validate()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        validate()
        yield
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--guard-executor", action="store_true")
    parser.add_argument("--expected-executor", help="require the already selected provisioning identity")
    parser.add_argument("--maintenance-transition", action="store_true",
                        help="explicitly authorize an incompatible package transition")
    parser.add_argument("--live-update", nargs=4, metavar=("NODE", "REVISION", "ARCHIVE", "CURRENT"),
                        help="verify an enrolled receiver and switch compatible packages only")
    parser.add_argument("--recover-executor", metavar="EXPECTED_RELATIVE_RELEASE")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("root is required for package installation")
    if args.expected_executor is not None and not args.guard_executor:
        parser.error("--expected-executor requires --guard-executor")
    if args.live_update is not None and (
            args.maintenance_transition or args.recover_executor is not None
            or args.expected_executor is None or args.source is None
            or args.root != Path("/opt/gway-remote")
            or args.source.resolve() != Path(__file__).resolve().parents[1]):
        parser.error("live update requires the guarded selected account and canonical source and root")
    # Ordinary root installer and a future maintenance supervisor share the
    # same inode. No new freeze on compatible package updates.
    with package_installation_lock(args.root):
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
        guarded = args.guard_executor or args.maintenance_transition or policy.exists() or policy.is_symlink() or (
            args.root / GATE_JOURNAL).exists()
        if args.recover_executor is not None:
            if args.source is not None:
                parser.error("recovery does not install a source")
            ExecutorGate(args.root).recover(args.recover_executor)
            print(json.dumps({"recovered": True}))
        else:
            if args.source is None:
                parser.error("--source required for installation")
            if args.expected_executor is not None and required_selected_user(policy) != args.expected_executor:
                raise PermissionError("protected policy differs from preflight selection")
            gate = ExecutorGate(args.root) if guarded else None
            if args.expected_executor is not None and gate.user != args.expected_executor:
                raise PermissionError("guarded executor differs from preflight selection")
            result = install(args.source, args.root, gate=gate,
                             maintenance_transition=args.maintenance_transition,
                             live_update=args.live_update)
            if args.live_update is not None:
                result.update(node=args.live_update[0], revision=args.live_update[1],
                              verified=True)
            print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
