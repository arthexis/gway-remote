"""Manual ABB runner only. Keep snapshots and all transaction material off Actions."""

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import time
from contextlib import closing

DB = Path("/var/lib/ocpp-reports/warehouse.sqlite")
ROOT = Path("/home/ubuntu/.local/state/abb-reports-history")


def require(condition):
    if not condition:
        raise ValueError("Maintenance guard refused operation")


def private(path, directory=False):
    s = path.lstat()
    require(s.st_uid == os.getuid() and not s.st_mode & 0o077)
    require(
        stat.S_ISDIR(s.st_mode)
        if directory
        else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    )
    return path


def write(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def checksum(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            h.update(block)
    return h.hexdigest()


def source(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)


def check_copy(path):
    with closing(source(path)) as db:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
        for table in ("collector_latest", "collector_cursors"):
            db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()


MAX_WAL = 512 * 1024**2
MAX_SECONDS = 1200
RESERVE = 1024**3


def pin(src):
    src.execute("PRAGMA query_only=ON")
    src.execute("BEGIN")
    # BEGIN alone is deferred. Force an actual snapshot before inspecting mode.
    src.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    if src.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        print("backup refused: WAL required; journal mode unchanged", flush=True)
        raise ValueError("Unapproved writer blocking risk")
    return src.execute("PRAGMA page_count").fetchone()[0], src.execute(
        "PRAGMA page_size"
    ).fetchone()[0]


def copy_snapshot(db, dest, snap):
    wal = db.with_name(db.name + "-wal")
    start = time.monotonic()
    last = start
    copied = busy = peak = 0
    with closing(source(db)) as src:
        pages, page_size = pin(src)
        size = pages * page_size

        def guard():
            nonlocal peak
            peak = max(peak, wal.stat().st_size)
            require(peak <= MAX_WAL and time.monotonic() - start < MAX_SECONDS)
            require(shutil.disk_usage(db.parent).free > RESERVE)
            require(
                shutil.disk_usage(dest).free
                > RESERVE + size + (pages - copied) * page_size
            )

        def progress(status, left, total):
            nonlocal copied, busy, last
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                busy += 1
            else:
                require(total == pages and copied <= total - left <= pages)
                copied = total - left
            now = time.monotonic()
            if now - last >= 15 or not left:
                print(
                    "backup pages",
                    copied,
                    pages,
                    "busy",
                    busy,
                    "peak WAL bytes",
                    peak,
                    flush=True,
                )
                last = now
            guard()

        guard()
        try:
            with closing(sqlite3.connect(snap)) as dst:
                src.backup(
                    dst,
                    pages=max(1, 1048576 // page_size),
                    progress=progress,
                    sleep=0.1,
                )
        except Exception:
            print(
                "backup aborted at pages",
                copied,
                pages,
                "busy",
                busy,
                "peak WAL bytes",
                peak,
                flush=True,
            )
            raise
        finally:
            src.rollback()
    require(copied == pages and snap.stat().st_size == size)
    return dict(
        pages=pages,
        page_size=page_size,
        busy=busy,
        peak_wal=peak,
        seconds=round(time.monotonic() - start, 3),
    )


def backup(db, dest):
    require(db.is_file() and not db.is_symlink())
    require(shutil.disk_usage(dest.parent).free > 4 * db.stat().st_size + 1024**3)
    dest.mkdir(mode=0o700)
    snap = dest / "warehouse.sqlite"
    restored = dest / "restore.sqlite"
    lineage = db.with_name(db.name + ".lineage.json")
    evidence = lineage.read_bytes()
    write(dest / lineage.name, evidence)
    stats = copy_snapshot(db, dest, snap)
    require(shutil.disk_usage(dest).free > snap.stat().st_size + RESERVE)
    check_copy(snap)
    shutil.copyfile(snap, restored)
    check_copy(restored)
    digest = checksum(snap)
    require(checksum(restored) == digest and lineage.read_bytes() == evidence)
    proof = dict(
        sha256=digest,
        size=snap.stat().st_size,
        verified=int(time.time()),
        lineage=hashlib.sha256(evidence).hexdigest(),
        restored=True,
        snapshot=stats,
        backup_run=dest.name,
        workflow_sha=os.environ["GITHUB_SHA"],
    )
    write(dest / "verified.json", json.dumps(proof).encode())
    return proof


def verified(root, key, db, fresh):
    require(re.fullmatch(r"[0-9]+-[0-9]+", key))
    folder = private(root / key, True)
    proof = json.loads(private(folder / "verified.json").read_bytes())
    require(proof["restored"] is True and proof["backup_run"] == key)
    require(proof["workflow_sha"] == os.environ["GITHUB_SHA"])
    require(private(folder / "warehouse.sqlite").stat().st_size == proof["size"])
    require(checksum(private(folder / "restore.sqlite")) == proof["sha256"])
    require(checksum(private(folder / "warehouse.sqlite")) == proof["sha256"])
    require(
        checksum(private(folder / "warehouse.sqlite.lineage.json")) == proof["lineage"]
    )
    if fresh:
        require(0 <= time.time() - proof["verified"] <= 7200)
        require(checksum(db.with_name(db.name + ".lineage.json")) == proof["lineage"])
    return proof


def history(op, rev, key, preview, run):
    require(
        op in ("preview", "import", "rollback") and re.fullmatch("[0-9a-f]{40}", rev)
    )
    require(preview == "" if op == "preview" else re.fullmatch("[0-9a-f]{64}", preview))
    release = Path("/opt/ocpp-reports/releases") / (rev + "-pkg")
    require(Path("/opt/ocpp-reports/current").resolve() == release)
    proof = verified(ROOT, key, DB, op != "rollback")
    stage = private(ROOT / "stage", True)
    request = json.loads(private(stage / "request.json").read_bytes())
    sha = request["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", sha))
    manifest = json.loads(private(stage / (sha + ".json")).read_bytes())
    require(
        manifest["format"] == "interface-json-sanitized"
        and manifest["attested"] is True
    )
    require(checksum(private(stage / (sha + ".sanitized.json"))) == sha)
    token = secrets.token_hex(32)
    token_file = stage / "token.sha256"
    scratch = stage / (run + ".token")
    write(scratch, hashlib.sha256(token.encode()).hexdigest().encode())
    scratch.replace(token_file)
    private(token_file)
    args = [
        str(release / "venv/bin/ocpp-reports"),
        "history",
        "--database",
        str(DB),
        "--stage",
        str(stage),
        "--source-id",
        manifest["source_id"],
        "--charge-point-id",
        manifest["charge_point_id"],
        "--sha256",
        sha,
    ]

    def call(action):
        cmd = args + ["--action", action]
        if action != "preview":
            cmd += ["--preview", preview]
        result = subprocess.run(
            cmd,
            env={"PATH": "/usr/bin:/bin", "REPORTS_HISTORY_TOKEN": token},
            capture_output=True,
            timeout=900,
        )
        require(result.returncode == 0)
        return json.loads(result.stdout)

    if op == "rollback":
        result = call(op)
    else:
        result = call("preview")
        require(result["valid"] and result["counts"] == request["counts"])
        require(set(result["counts"]) == {"matched", "new", "held"})
        require(result["new_energy_wh"] == request["new_energy_wh"])
        require(
            all(
                i["zero_energy"]
                for i in result["records"]
                if i["disposition"] == "held"
            )
        )
        if op == "import":
            require(
                result["preview"] == preview
                and shutil.disk_usage(stage).free > 2 * DB.stat().st_size
            )
            result = call(op)
    write(
        ROOT / (run + ".receipt"),
        json.dumps(dict(result=result, backup=proof, revision=rev)).encode(),
    )
    print("Completed", op, "preview digest", result["preview"])


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    private(ROOT, True)
    run = os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
    require(re.fullmatch("[0-9]+-[0-9]+", run))
    op = os.environ["OP"]
    if op == "backup":
        proof = backup(DB, ROOT / run)
        print("Verified private backup", run, proof["size"], proof["sha256"])
    else:
        history(
            op, os.environ["REV"], os.environ["BACKUP_RUN"], os.environ["PREVIEW"], run
        )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(
            "ABB maintenance failed. Inspect private state before further action."
        ) from None
