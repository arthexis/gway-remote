"""Single bounded journal transition, no service manipulation or backup."""

from contextlib import closing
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


def runtime():
    libs = {
        Path(line.split()[-1])
        for line in Path("/proc/self/maps").read_text().splitlines()
        if "/libsqlite3.so" in line
    }
    require(len(libs) == 1, "unexpected sqlite library")
    library = libs.pop()
    require(
        library.is_file() and library.stat().st_uid == 0, "sqlite library ownership"
    )
    version = command("dpkg-query", "-W", "-f=${Version}", "libsqlite3-0:amd64")
    require(
        command("dpkg-query", "-S", str(library)).startswith("libsqlite3-0:amd64:"),
        "unverified sqlite package",
    )
    print("SQLite runtime", sqlite3.sqlite_version, "package", version, flush=True)
    fixed = sqlite3.sqlite_version_info >= (
        3,
        51,
        3,
    ) or sqlite3.sqlite_version_info in ((3, 44, 6), (3, 50, 7))
    if (
        not fixed
        and sqlite3.sqlite_version_info == (3, 45, 1)
        and re.fullmatch(r"3\.45\.1-1ubuntu2\.[0-9]+", version)
    ):
        fixed = (
            int(version.rsplit(".", 1)[1]) >= 13
            and "VERSION_CODENAME=noble"
            in Path("/etc/os-release").read_text().splitlines()
        )
    require(fixed, "WAL-reset fix not verified")
    return version, library.stat().st_ctime


def services(updated):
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
    require(
        {
            "ocpp-csms.service",
            "ocpp-reports-collector.service",
            "ocpp-reports-ingest.service",
            "ocpp-reports-dashboard-admin.service",
        }
        <= names,
        "service missing",
    )
    state = {}
    for name in sorted(names):
        props = dict(
            line.split("=", 1)
            for line in command(
                "systemctl", "show", name, "-p", "MainPID,User,Group,ActiveState"
            ).splitlines()
        )
        pid = int(props["MainPID"])
        require(pid > 0 and props["ActiveState"] == "active", "inactive unit")
        if name != "ocpp-csms.service":
            require(
                (props["User"], props["Group"]) == ("ocpp-reports", "ocpp"),
                "unexpected service identity",
            )
            ticks = int(
                Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            )
            started = (
                time.time()
                - float(Path("/proc/uptime").read_text().split()[0])
                + ticks / os.sysconf("SC_CLK_TCK")
            )
            require(started > updated, "service predates sqlite library")
        state[name] = pid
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


def main():
    op = os.environ["OP"]
    require(op in ("inspect", *MODES), "operation")
    STATE.mkdir(mode=0o700, exist_ok=True)
    st = STATE.lstat()
    require(
        stat.S_ISDIR(st.st_mode)
        and st.st_uid == os.getuid()
        and stat.S_IMODE(st.st_mode) == 0o700,
        "private state",
    )
    package, updated = runtime()
    units = services(updated)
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
    # The warehouse directory is setgid. SQLite derives the sidecar mode from the DB.
    os.umask(0o007)
    elapsed = transition(DB, op)
    print("transition ms", elapsed, flush=True)
    require(services(updated) == units and storage() == identity, "postflight changed")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(
            type(exc).__name__ + "; inspect state before any further action"
        ) from None
