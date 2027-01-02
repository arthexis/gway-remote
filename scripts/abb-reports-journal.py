"""Require a verified DELETE backup before a bounded journal transition."""

from contextlib import closing
import _sqlite3
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import time
import tempfile

DB = Path("/var/lib/ocpp-reports/warehouse.sqlite")
STATE = Path("/home/ubuntu/.local/state/abb-reports-journal")
MODES = {"enable-wal": ("delete", "wal"), "revert-delete": ("wal", "delete")}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def command(*args):
    return subprocess.check_output(
        args, text=True, timeout=3, stderr=subprocess.DEVNULL
    ).strip()


# Reviewed Ubuntu archive chain in docs/abb-reports-journal.md. No ranges.
PACKAGE = "libsqlite3-0:amd64"
LIBRARY = Path("/usr/lib/x86_64-linux-gnu/libsqlite3.so.0.8.6")
BUILDS = {
    "3.45.1-1ubuntu2.15": {
        "source": "a90c73bd8f06b8cb167b7d5391635a32c003e960d29f5e5fa41c2be1fed4ba5a",
        "patch": "24c87cda0cf0e47c045a6ade0e935482208ab184d4265fd7770c73e83f7e9aa2",
        "deb": "56085db09d8aa11091fcc7d419df102a77ef4fefa8a197724069db2ca6d1df79",
        "elf": "d6f693bbe436937f429ed0456790d772fdb7e0c39b046761a26f032201fbd0b4",
    }
}
CLIENTS = {
    "ocpp-reports-" + role + ".service"
    for role in ("collector", "ingest", "lcd-hook", "dashboard",
                 "dashboard-admin", "dashboard-audi")
}
PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup")
CSMS = "ocpp-csms.service"


def approved(version, sha):
    build = BUILDS.get(version)
    require(
        build and set(build) == {"source", "patch", "deb", "elf"}
        and all(re.fullmatch("[0-9a-f]{64}", v) for v in build.values())
        and build["elf"] == sha,
        "WAL-reset fix not verified",
    )
    return dict(version=version, **build)


def mapped(pid, library, extension):
    # The name alone survives upgrades and may point at a different inode.
    expected = {LIBRARY: library, Path(_sqlite3.__file__).resolve(): extension}
    seen = set()
    for line in (PROC / str(pid) / "maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or "sqlite" not in fields[5].lower():
            continue
        _, flags, _, device, inode, filename = fields
        path = Path(filename)
        require(path in expected, "unexpected or deleted SQLite mapping")
        info = expected[path]
        major, minor = device.split(":")
        require(
            (os.makedev(int(major, 16), int(minor, 16)), int(inode))
            == (info.st_dev, info.st_ino),
            "SQLite mapping identity changed",
        )
        if "x" in flags:
            seen.add(path)
    require(seen == set(expected), "SQLite client mappings incomplete")


def runtime():
    require("VERSION_CODENAME=noble" in Path("/etc/os-release").read_text().splitlines()
            and sqlite3.sqlite_version_info == (3, 45, 1), "unreviewed platform")
    version = command("dpkg-query", "-W", "-f=${Version}", PACKAGE)
    require(
        command("dpkg-query", "-S", str(LIBRARY)) == f"{PACKAGE}: {LIBRARY}",
        "unverified sqlite package",
    )
    library = LIBRARY.lstat()
    extension = Path(_sqlite3.__file__).resolve().stat()
    for info in (library, extension):
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022, "sqlite library ownership")
    evidence = approved(version, digest(LIBRARY))
    dynamic = command("readelf", "-d", str(Path(_sqlite3.__file__).resolve()))
    require(any("(NEEDED)" in line and "[libsqlite3.so.0]" in line
                for line in dynamic.splitlines()), "unverified SQLite linkage")
    mapped("self", library, extension)
    require(library == LIBRARY.lstat(), "library changed during inspection")
    evidence["objects"] = [
        [s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size]
        for s in (library, extension)
    ]
    return evidence, (library, extension)


def members(group, pid):
    require(group.startswith("/system.slice/") and ".." not in group.split("/"),
            "unexpected service cgroup")
    folder = CGROUP / group.lstrip("/")
    require(not any(p.is_dir() for p in folder.iterdir()), "nested service cgroup")
    result = {int(p) for p in (folder / "cgroup.procs").read_text().splitlines()}
    require(pid in result and min(result) > 0, "missing service process")
    return result


def client_identity(pid, objects):
    def start():
        return int((PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19])

    ticks = start()
    started = (time.time() - float((PROC / "uptime").read_text().split()[0])
               + ticks / os.sysconf("SC_CLK_TCK"))
    require(started > max(s.st_ctime for s in objects), "service predates sqlite library")
    mapped(pid, *objects)
    require(start() == ticks, "client changed")
    return [pid, ticks]


def check_holders(clients):
    # Never treat unreadable process descriptors as evidence of no open clients.
    require("hidepid" not in command("findmnt", "-n", "-o", "OPTIONS", "-T", "/proc"),
            "restricted process inventory")
    warehouse = DB.stat()
    for process in PROC.iterdir():
        if not process.name.isdecimal() or int(process.name) in clients:
            continue
        try:
            for fd in (process / "fd").iterdir():
                try:
                    info = fd.stat()
                except FileNotFoundError:
                    continue
                require(not os.path.samestat(info, warehouse), "unreviewed warehouse client")
        except PermissionError:
            raise ValueError("warehouse client inventory unavailable") from None
        except FileNotFoundError:
            require(not process.exists(), "incomplete process inventory")


def services(objects):
    units = command(
        "systemctl",
        "list-units",
        "--type=service",
        "--state=active",
        "--plain",
        "--no-legend",
        "ocpp-reports*.service",
        "ocpp-csms.service",
    )
    names = {line.split()[0] for line in units.splitlines()}
    require((CLIENTS | {CSMS}) <= names, "service missing")
    state = {}
    clients = set()
    for name in sorted(names):
        props = dict(
            line.split("=", 1)
            for line in command(
                "systemctl", "show", name, "-p", "MainPID,User,Group,ActiveState,ControlGroup"
            ).splitlines()
        )
        pid = int(props["MainPID"])
        require(pid > 0 and props["ActiveState"] == "active", "inactive unit")
        if name == CSMS:
            state[name] = pid
            continue
        require((props["User"], props["Group"]) == ("ocpp-reports", "ocpp"),
                "unexpected service identity")
        group = props["ControlGroup"]
        require(group == "/system.slice/" + name, "unexpected unit identity")
        pids = members(group, pid)
        state[name] = [pid, [client_identity(p, objects) for p in sorted(pids)]]
        require(members(group, pid) == pids, "service workers changed")
        clients.update(pids)
    check_holders(clients)
    return state


def storage():
    s = DB.lstat()
    d = DB.parent.lstat()
    group = grp.getgrnam("ocpp").gr_gid
    owner = pwd.getpwnam("ocpp-reports").pw_uid
    require(
        stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and stat.S_ISDIR(d.st_mode),
        "unexpected paths",
    )
    require(
        (s.st_uid, d.st_uid, s.st_gid, d.st_gid) == (owner, owner, group, group),
        "unexpected ownership",
    )
    require(
        stat.S_IMODE(s.st_mode) == 0o660 and stat.S_IMODE(d.st_mode) == 0o2770,
        "unexpected permissions",
    )
    require(
        os.access(DB, os.R_OK | os.W_OK) and os.access(DB.parent, os.W_OK | os.X_OK),
        "access",
    )
    require(
        command("findmnt", "-n", "-o", "FSTYPE", "-T", str(DB)) == "ext4", "filesystem"
    )
    require(shutil.disk_usage(DB.parent).free > 4 * s.st_size + 1024**3, "space")
    require(not os.path.lexists(str(DB) + "-journal"), "rollback journal present")
    return s.st_dev, s.st_ino


def state(db):
    return {
        s: n for s, n in db.execute("SELECT source_id,sequence FROM collector_cursors")
    }


def sidecars(path):
    group = path.stat().st_gid
    for ext in ("-wal", "-shm"):
        side = Path(str(path) + ext)
        entry = side.lstat()
        require(
            stat.S_ISREG(entry.st_mode)
            and entry.st_nlink == 1
            and entry.st_gid == group
            and stat.S_IMODE(entry.st_mode) == 0o660,
            "sidecar ownership or mode",
        )


def observe(path):
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    ) as db:
        return db.execute("PRAGMA journal_mode").fetchone()[0], state(db)


def transition(path, op):
    old, new = MODES[op]
    started = time.monotonic()
    with closing(
        sqlite3.connect(
            path.as_uri() + "?mode=rw", uri=True, timeout=0.25, isolation_level=None
        )
    ) as db:
        require(
            db.execute("PRAGMA journal_mode").fetchone() == (old,),
            "unexpected starting mode",
        )
        before = state(db)
        if old == "wal":
            require(
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0),
                "busy checkpoint",
            )
        require(time.monotonic() - started < 1, "transition budget")
        require(
            db.execute("PRAGMA journal_mode=" + new).fetchone() == (new,),
            "mode refused",
        )
        print("mode returned", new, flush=True)
    if new == "wal":
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.25)
        ) as check:
            state(check)
            sidecars(path)
    mode, after = observe(path)
    require(
        mode == new and all(after.get(k, -1) >= v for k, v in before.items()),
        "verify mode and cursors",
    )
    return round((time.monotonic() - started) * 1000, 2)


CAPTURE_LIMIT = 12
CHUNK = 1024**2


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def no_sidecars(path):
    require(
        not any(
            os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")
        ),
        "journal present",
    )


def preflight(path, folder):
    # Private temporary write plus read of a bounded prefix. No page bytes logged.
    n = min(path.stat().st_size, 128 * CHUNK)
    start = time.monotonic()
    with path.open("rb") as src, tempfile.TemporaryFile(dir=folder) as sample:
        remaining = n
        while remaining:
            b = src.read(min(remaining, CHUNK))
            require(b, "short read")
            sample.write(b)
            remaining -= len(b)
        sample.flush()
        os.fsync(sample.fileno())
    estimate = (time.monotonic() - start) * path.stat().st_size / n
    print("estimated capture seconds", round(estimate, 2), flush=True)
    require(estimate < CAPTURE_LIMIT * 0.8, "estimated pause too long")


def copy_delete(path, folder):
    target = folder / "warehouse.sqlite"
    lineage = path.with_name(path.name + ".lineage.json")
    require(lineage.is_file() and not lineage.is_symlink(), "lineage")
    no_sidecars(path)
    # Hold the raw source fd open through rollback. Closing a second descriptor
    # for the same inode while locked could release process-wide POSIX locks.
    with (
        path.open("rb") as raw,
        target.open("xb") as dst,
        closing(
            sqlite3.connect(
                path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=0.25
            )
        ) as db,
    ):
        started = time.monotonic()
        db.execute("BEGIN IMMEDIATE")
        try:
            require(
                db.execute("pragma journal_mode").fetchone() == ("delete",),
                "expected DELETE",
            )
            no_sidecars(path)
            meta = lineage.read_bytes()
            require(isinstance(json.loads(meta), list), "invalid lineage")
            before = state(db)
            info = os.fstat(raw.fileno())
            require(os.path.samestat(path.stat(), info), "identity changed")
            require(
                info.st_size
                == db.execute("pragma page_size").fetchone()[0]
                * db.execute("pragma page_count").fetchone()[0],
                "size mismatch",
            )
            while chunk := raw.read(CHUNK):
                require(
                    time.monotonic() - started < CAPTURE_LIMIT,
                    "capture budget exceeded",
                )
                dst.write(chunk)
            dst.flush()
            require(
                dst.tell() == info.st_size
                and path.stat().st_mtime_ns == info.st_mtime_ns,
                "capture changed",
            )
            require(
                meta == lineage.read_bytes() and before == state(db), "evidence changed"
            )
            no_sidecars(path)
            require(
                time.monotonic() - started < CAPTURE_LIMIT, "capture budget exceeded"
            )
        finally:
            db.rollback()
            elapsed = time.monotonic() - started
            print("write gate seconds", round(elapsed, 3), flush=True)
        # Only the captured private bytes are used from this point onwards.
        os.fsync(dst.fileno())
    save(folder / "warehouse.sqlite.lineage.json", meta)
    return elapsed


def integrity(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        require(
            db.execute("pragma journal_mode").fetchone() == ("delete",), "copy mode"
        )
        require(
            db.execute("pragma integrity_check").fetchall() == [("ok",)], "integrity"
        )
        db.execute("select 1 from collector_latest limit 1").fetchone()
        return state(db)


def protect(path, folder, proof):
    folder.mkdir(mode=0o700)
    preflight(path, folder)
    started = time.monotonic()
    pause = copy_delete(path, folder)
    backup = folder / "warehouse.sqlite"
    restored = folder / "restore.sqlite"
    sidecar = folder / "warehouse.sqlite.lineage.json"
    original = integrity(backup)
    with backup.open("rb") as src, restored.open("xb") as dst:
        shutil.copyfileobj(src, dst, CHUNK)
        dst.flush()
        os.fsync(dst.fileno())
    save(folder / "restore.sqlite.lineage.json", sidecar.read_bytes())
    require(integrity(restored) == original, "restore cursors")
    sha = digest(backup)
    require(
        digest(restored) == sha
        and digest(sidecar) == digest(folder / "restore.sqlite.lineage.json"),
        "restore mismatch",
    )
    receipt = dict(
        proof=proof,
        sha256=sha,
        lineage=digest(sidecar),
        pause=pause,
        size=backup.stat().st_size,
        verified=time.time(),
    )
    save(folder / "verified.json", json.dumps(receipt).encode())
    print(
        "DELETE restore verified", sha, "seconds", round(time.monotonic() - started, 2)
    )


def check_backup(path, folder, proof):
    receipt = json.loads((folder / "verified.json").read_bytes())
    require(
        receipt["proof"] == proof and 0 <= time.time() - receipt["verified"] < 3600,
        "stale DELETE backup",
    )
    for name in ("warehouse.sqlite", "restore.sqlite"):
        require(digest(folder / name) == receipt["sha256"], "backup hash")
        require(
            digest(folder / (name + ".lineage.json")) == receipt["lineage"],
            "lineage hash",
        )
    require(
        digest(path.with_name(path.name + ".lineage.json")) == receipt["lineage"],
        "lineage changed",
    )
    cursors = integrity(folder / "restore.sqlite")
    mode, current = observe(path)
    require(
        mode == "delete" and all(current.get(k, -1) >= v for k, v in cursors.items()),
        "cursor mismatch",
    )


def main():
    op = os.environ["OP"]
    require(op in ("inspect", "backup-delete", *MODES), "operation")
    package, objects = runtime()
    STATE.mkdir(mode=0o700, exist_ok=True)
    st = STATE.lstat()
    require(
        stat.S_ISDIR(st.st_mode)
        and st.st_uid == os.getuid()
        and stat.S_IMODE(st.st_mode) == 0o700,
        "private state",
    )
    units = services(objects)
    identity = storage()
    mode, _ = observe(DB)
    print("mode", mode, "services", len(units), flush=True)
    if mode == "delete":
        require(
            not any(os.path.lexists(str(DB) + ext) for ext in ("-wal", "-shm")),
            "unexpected sidecars",
        )
    proof = dict(
        package=package,
        units=units,
        identity=list(identity),
        mode=mode,
        revision=os.environ["REV"],
        workflow=os.environ["GITHUB_SHA"],
    )

    def unchanged():
        return (
            runtime()[0] == package
            and services(objects) == units
            and storage() == identity
        )

    if op == "inspect":
        raw = json.dumps(dict(proof=proof, issued=time.time()), sort_keys=True).encode()
        key = hashlib.sha256(raw).hexdigest()
        with (STATE / key).open("xb") as f:
            f.write(raw)
        print("inspection", key)
        return
    key = os.environ["INSPECTION"]
    require(re.fullmatch("[0-9a-f]{64}", key), "inspection required")
    raw = (STATE / key).read_bytes()
    record = json.loads(raw)
    require(
        hashlib.sha256(raw).hexdigest() == key
        and record["proof"] == proof
        and 0 <= time.time() - record["issued"] < 600,
        "inspection stale",
    )
    with (STATE / (key + ".claimed")).open("xb") as f:
        f.write(os.environ["GITHUB_RUN_ID"].encode())
    if op == "backup-delete":
        require(mode == "delete", "wrong journal mode")
        protect(DB, STATE / os.environ["GITHUB_RUN_ID"], proof)
        require(unchanged(), "postflight changed")
        return
    if op == "enable-wal":
        previous = os.environ["DELETE_RUN"]
        require(re.fullmatch("[1-9][0-9]{0,18}", previous), "backup id")
        check_backup(DB, STATE / previous, proof)
    require(unchanged(), "preflight changed")
    require(0 <= time.time() - record["issued"] < 600, "inspection expired")
    # The warehouse directory is setgid. SQLite derives the sidecar mode from the DB.
    os.umask(0o007)
    elapsed = transition(DB, op)
    print("transition ms", elapsed, flush=True)
    require(unchanged(), "postflight changed")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(
            type(exc).__name__ + "; inspect state before any further action"
        ) from None
