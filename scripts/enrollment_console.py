"""Local, forward-only recovery of one admitted enrollment quarantine attempt."""
from contextlib import closing, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
UNIT = "gway-remote-watchtower-enroll.service"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def require(ok):
    if not ok:
        raise RuntimeError("recovery guard")


def run(*args):
    return subprocess.run(args, cwd=ROOT, env=ENV, check=True, capture_output=True,
                          stdin=subprocess.DEVNULL, text=True, timeout=90).stdout.strip()


def protected(path, directory=False, mode=None):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == 0 and not info.st_mode & 0o022)
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if mode is not None:
        require(stat.S_IMODE(info.st_mode) == mode)


def checkout(sha):
    for directory in (ROOT, *ROOT.parents):
        protected(directory, True)
    require(run("git", "rev-parse", "HEAD") == sha)
    require(not run("git", "status", "--porcelain", "--untracked-files=all"))
    require(not run("git", "ls-files", "--others"))
    require(run("git", "remote", "get-url", "origin").rstrip("/") in (
        "https://github.com/arthexis/gway-remote.git", "https://github.com/arthexis/gway-remote"))
    for folder in ("scripts", "gway_remote", "ansible"):
        protected(ROOT / folder, True)
        for path in (ROOT / folder).rglob("*"):
            protected(path, path.is_dir())


def lock():
    user = pwd.getpwnam("ubuntu")
    path = Path(user.pw_dir) / ".local/state/gway-remote/deploy.lock"
    require(path.resolve(strict=True) == path)
    parent = path.parent.stat()
    require(parent.st_uid == user.pw_uid and not parent.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == user.pw_uid
                and not info.st_mode & 0o077)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(info, path.lstat()))
    except BaseException:
        os.close(fd)
        raise
    return fd, path


def load_release():
    global m, q, pkg
    sys.path.insert(0, str(ROOT))
    from gway_remote import enrollment_maintenance_preflight as m
    from gway_remote import enrollment_quarantine as q
    from gway_remote import enrollment_package as pkg


def bind(sha, run_id):
    require(re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("[1-9][0-9]{0,19}", run_id))
    m.protected_storage()
    return m.BACKUPS / ("enrollment-admitted-" + run_id)


def mark(folder, phase, data=b"verified"):
    require(phase in ("admitted", "starting", "complete"))
    protected(folder, True, 0o700)
    fd, temp = tempfile.mkstemp(dir=folder)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    require(not os.path.lexists(folder / phase))
    os.rename(temp, folder / phase)
    pkg.sync_dir(folder)


def anchor(folder):
    protected(folder, True, 0o700)
    protected(folder / "admitted", mode=0o600)
    fingerprint = hashlib.sha256((folder / "admitted").read_bytes()).hexdigest()
    return m.FENCE.parent / (".enrollment-owner-" + fingerprint)


def check_owner(folder, *, armed=True):
    """The immutable admission, current generation and live guard must agree."""
    ref = anchor(folder)
    m._fence_parent(m.FENCE, os.geteuid())
    info = ref.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and ref.read_bytes() == m.FENCE_CONTENT)
    require(os.path.samestat(info, (ref.parent / ".enrollment-current").lstat()))
    if armed:
        m.verify_fence()
        require(os.path.samestat(info, m.FENCE.lstat()) and info.st_nlink == 3)
    else:
        require(not os.path.lexists(m.FENCE) and info.st_nlink == 2)


def arm_owned(folder, *, new=False):
    # Only a new admitted run may advance the generation. Keep the hidden
    # anchor after release so inode reuse cannot revive an earlier receipt.
    ref = anchor(folder)
    m._fence_parent(m.FENCE, os.geteuid())
    require(not os.path.lexists(m.FENCE))
    if new:
        current = ref.parent / ".enrollment-current"
        if os.path.lexists(current):
            info = current.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 2
                    and current.read_bytes() == m.FENCE_CONTENT)
        q._save(ref, m.FENCE_CONTENT)
        pending = ref.with_suffix(".pending")
        os.link(ref, pending)
        os.replace(pending, current)
        pkg.sync_dir(ref.parent)
    check_owner(folder, armed=False)
    os.link(ref, m.FENCE)
    pkg.sync_dir(ref.parent)
    check_owner(folder)


def record(sha, run_id, ticket, phase):
    """Called from the already admitted, locked quarantine workflow only."""
    load_release()
    folder = bind(sha, run_id)
    require(re.fullmatch("[a-f0-9]{64}", ticket))
    if phase == "admitted":
        require(not os.path.lexists(m.FENCE))
        folder.mkdir(mode=0o700)
        pkg.sync_dir(folder.parent)
        info = m.LEDGER.stat()
        mark(folder, phase, json.dumps([sha, run_id, ticket, info.st_dev, info.st_ino]).encode())
        arm_owned(folder, new=True)
    else:
        _, approved, started = receipt(sha, run_id)
        require(approved == ticket)
        if phase == "verify":
            require(not started)
            check_owner(folder)
            return
        if phase == "starting":
            require(not started)
            check_owner(folder)
            mark(folder, phase)
            m.release_fence()
            return
        if phase == "complete":
            require(started)
            check_owner(folder, armed=False)
            try:
                healthy()
            except BaseException:
                contain(folder)
                raise
        mark(folder, phase)


def receipt(sha, run_id):
    folder = bind(sha, run_id)
    protected(folder, True, 0o700)
    protected(folder / "admitted", mode=0o600)
    require(not os.path.lexists(folder / "complete"))
    info = m.LEDGER.stat()
    data = json.loads((folder / "admitted").read_bytes())
    require(data == [sha, run_id, data[2], info.st_dev, info.st_ino])
    require(re.fullmatch("[a-f0-9]{64}", data[2]))
    started = folder / "starting"
    if os.path.lexists(started):
        protected(started, mode=0o600)
        require(started.read_bytes() == b"verified")
    armed = os.path.lexists(m.FENCE)
    require(armed or started.exists())
    check_owner(folder, armed=armed)
    return folder, data[2], started.exists()


def ctl(action):
    run("systemctl", action, UNIT)


def prop(name):
    return run("systemctl", "show", "--property=" + name, "--value", UNIT)


def wiring():
    run("systemctl", "is-enabled", "--quiet", UNIT)
    command = prop("ExecStart")
    require("/usr/local/sbin/gway-remote-watchtower watchtower serve " in command
            and "--host 127.0.0.1 " in command and "--port 8788 " in command
            and "--ledger " + str(m.LEDGER) + " " in command)
    protected(Path("/etc/systemd/system") / UNIT)
    protected(Path("/etc/gway-remote/watchtower.json"))
    protected(m.INSTALLED.parent, True)
    m.verify_launcher()


def fenced(folder):
    check_owner(folder)
    require(prop("DropInPaths").split()[-1] == str(m.FENCE))
    require(prop("ActiveState") == "inactive" and prop("MainPID") == "0")


def schema():
    with closing(sqlite3.connect(m.LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return m.ready(db, m.now())


def idle(before):
    ids = {tuple(entry[:2]) for entry in before.values()}
    for folder in Path("/proc").glob("[0-9]*/fd"):
        try:
            for fd in folder.iterdir():
                try:
                    info = fd.stat()
                except FileNotFoundError:
                    continue
                require((info.st_dev, info.st_ino) not in ids)
        except FileNotFoundError:
            continue


def checksum(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1048576), b""):
            h.update(data)
    return h.hexdigest()


def recover_journal(incident, folder, recheck):
    """Let SQLite recover a hot rollback journal only after verified custody."""
    journal = Path(str(m.LEDGER) + "-journal")
    if not (incident / journal.name).exists():
        require(not os.path.lexists(journal))
        return
    recheck()
    fenced(folder)
    hashes = json.loads((incident / "hashes.json").read_bytes())
    require(set(hashes) == {m.LEDGER.name, journal.name})
    before = {}
    for path in (m.LEDGER, journal):
        protected(path)
        before[path] = q.identity(path.stat())
        require(checksum(path) == hashes[path.name] == checksum(incident / path.name))
    idle(before)
    require(all(q.identity(path.stat()) == info for path, info in before.items()))
    # mode=rw never creates a missing ledger. SQLite's pager alone handles
    # rollback on lock acquisition. Never edit or replay the journal ourselves.
    with closing(sqlite3.connect(m.LEDGER.as_uri() + "?mode=rw", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.execute("BEGIN EXCLUSIVE")
        try:
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
            require(not db.execute("PRAGMA foreign_key_check").fetchall())
            state = m.ready(db, m.now())
        finally:
            db.execute("ROLLBACK")
    pkg.sync_dir(m.LEDGER.parent)
    recheck()
    fenced(folder)
    require(state == schema())
    print("SQLite journal checked under exclusive lock", flush=True)


def capture(folder):
    """Preserve the complete quiescent SQLite set before opening it, including WAL."""
    target = Path(tempfile.mkdtemp(prefix="incident-", dir=folder))
    pkg.sync_dir(folder)

    def scan():
        found = {}
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(str(m.LEDGER) + suffix)
            if os.path.lexists(path):
                protected(path)
                found[path] = q.identity(path.stat())
        require(m.LEDGER in found)
        return found

    before = scan()
    idle(before)
    hashes = {}
    for path in before:
        copy = target / path.name
        with path.open("rb") as src, os.fdopen(
                os.open(copy, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        hashes[path.name] = checksum(copy)
        require(hashes[path.name] == checksum(path))
    idle(before)
    require(before == scan())
    q._save(target / "hashes.json", json.dumps(hashes, sort_keys=True).encode())
    pkg.sync_dir(target)
    return target


def installed():
    m.verify_installed(m.SOURCE, m.INSTALLED)
    m.verify_launcher()


def original(ticket):
    """Find the preserved inode by the original ticket, never by newest mtime."""
    expected = pkg.inventory(m.SOURCE)
    for private in m.INSTALLED.parent.glob(".enrollment-quarantine-*"):
        try:
            protected(private, True, 0o700)
            protected(private / "manifest.json", mode=0o600)
            manifest = json.loads((private / "manifest.json").read_bytes())
            if pkg.digest([expected, manifest]) != ticket:
                continue
            with ExitStack() as leases:
                require(q._scan(private / "gway_remote", expected, 0, leases) == manifest)
                for name, entry in manifest.items():
                    if entry[2] & 0o020:
                        copy = private / (hashlib.sha256(name.encode()).hexdigest() + ".bin")
                        protected(copy, mode=0o600)
                        require(hashlib.sha256(copy.read_bytes()).hexdigest() == entry[-1])
            return
        except (RuntimeError, OSError, ValueError):
            continue
    raise RuntimeError("unverified quarantine")


def refresh(incident):
    # Only the maintenance-mode refresh side effect. Preserve the old managed
    # drop-in. No additive code copy and no restart outside the fenced sequence.
    run("/usr/bin/python3", "-I", "-B", "-c",
        "import importlib.util as u; s=u.spec_from_file_location('satellite',"
        "'/opt/gway-remote-watchtower/gway_remote/wireguard_satellite.py'); "
        "m=u.module_from_spec(s); s.loader.exec_module(m); "
        "assert m.DEVICE_RE.fullmatch('ocpp-abb-1')")
    desired = (ROOT / "ansible/roles/watchtower_enrollment_production/files/managed-bootstrap.conf").read_bytes()
    target = m.FENCE.parent / "50-managed-bootstrap.conf"
    if os.path.lexists(target):
        protected(target)
        if target.read_bytes() == desired and stat.S_IMODE(target.stat().st_mode) == 0o644:
            return
        q._save(incident / "previous-managed.conf", target.read_bytes())
        pkg.sync_dir(incident)
    fd, temp = tempfile.mkstemp(dir=target.parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(desired)
        stream.flush()
        os.fchmod(stream.fileno(), 0o644)
        os.fsync(stream.fileno())
    os.replace(temp, target)
    pkg.sync_dir(target.parent)
    protected(target, mode=0o644)
    require(target.read_bytes() == desired)


def healthy():
    previous = None
    for _ in range(20):
        pid = prop("MainPID")
        sockets = run("ss", "-H", "-ltnp", "sport = :8788").splitlines()
        if (prop("ActiveState") == "active" and pid.isdecimal() and int(pid) > 1
                and len(sockets) == 1 and sockets[0].split()[3] == "127.0.0.1:8788"
                and "pid=" + pid + "," in sockets[0]):
            if previous == pid:
                return
            previous = pid
        else:
            previous = None
        time.sleep(1)
    raise RuntimeError("startup failed")


def contain(folder):
    if not os.path.lexists(m.FENCE):
        arm_owned(folder)
    check_owner(folder)
    run("systemctl", "daemon-reload")
    ctl("stop")
    if prop("ActiveState") == "failed":
        ctl("reset-failed")
    fenced(folder)


def forward(folder, ticket, starting, recheck):
    wiring()
    if os.path.lexists(m.FENCE):
        check_owner(folder)
    else:
        check_owner(folder, armed=False)
        # Only an admitted launch may have already released the fence.
        require(starting)
        installed()
        if prop("ActiveState") == "active":
            # A crash after a successful start needs only completion evidence.
            try:
                healthy()
            except RuntimeError:
                pass
            else:
                require(schema() == "current")
                original(ticket)
                recheck()
                mark(folder, "complete")
                print("RECOVERED: already active and verified")
                return
        require(prop("ActiveState") in ("inactive", "failed", "activating", "active"))
    contain(folder)
    print("Owner stopped and fenced", flush=True)
    incident = capture(folder)
    recover_journal(incident, folder, recheck)
    state = schema()
    require(state in ("legacy-pre-windows", "current"))
    print("Evidence saved. Ledger:", state, flush=True)
    if starting:
        require(state == "current")
    try:
        installed()
    except (RuntimeError, OSError):
        require(state == "legacy-pre-windows" and not starting)
        require(q.ticket(m.SOURCE, m.INSTALLED) == ticket)
        fenced(folder)
        q.exchange(m.SOURCE, m.INSTALLED, ticket)
        installed()
    original(ticket)
    fenced(folder)
    recheck()
    if state == "legacy-pre-windows":
        require(m.migrate_release(m.LEDGER, m.BACKUPS) == "migrated")
    require(schema() == "current")
    print("Package, quarantine and current ledger verified", flush=True)
    installed()
    refresh(incident)
    run("systemctl", "daemon-reload")
    wiring()
    fenced(folder)
    installed()
    require(schema() == "current")
    original(ticket)
    recheck()
    if not starting:
        mark(folder, "starting")
    try:
        check_owner(folder)
        m.release_fence()
        check_owner(folder, armed=False)
        run("systemctl", "daemon-reload")
        ctl("reset-failed")
        ctl("start")
        healthy()
        installed()
        mark(folder, "complete")
    except BaseException:
        contain(folder)
        raise
    print("RECOVERED: stable enrollment PID on 127.0.0.1:8788", flush=True)


def main():
    require(os.geteuid() == 0 and sys.flags.isolated and sys.dont_write_bytecode
            and sys.stdin.isatty() and sys.stdout.isatty() and not os.getenv("GITHUB_ACTIONS"))
    os.umask(0o077)
    sha, run_id = sys.argv[1:]
    checkout(sha)
    load_release()
    folder, ticket, starting = receipt(sha, run_id)
    phrase = "RECOVER FORWARD " + run_id + " " + sha
    require(input("Confirm exactly " + phrase + "\n> ") == phrase)
    fd, path = lock()

    def recheck():
        require(os.path.samestat(os.fstat(fd), path.lstat()))
        checkout(sha)
        require(receipt(sha, run_id)[:2] == (folder, ticket))

    try:
        require(receipt(sha, run_id) == (folder, ticket, starting))
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(1))
        forward(folder, ticket, starting, recheck)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit("STOP: recovery incomplete. Verify the service, fence and private evidence. Do not replay deployment.")
