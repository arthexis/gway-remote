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
from contextlib import closing, contextmanager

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


# Fixed owner-approved warehouse users. Ingest PartOf stops its Reports
# reader helper. Starting ingest also starts that required helper.
UNITS = tuple(
    "ocpp-reports-" + name + ".service"
    for name in (
        "collector",
        "ingest",
        "dashboard",
        "dashboard-admin",
        "dashboard-audi",
        "lcd-hook",
    )
)
READER = "ocpp-reports-csms-reader.service"
CSMS = "ocpp-csms.service"
CTL = "/usr/bin/systemctl"


def command(*args, timeout=6):
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=timeout
    ).stdout.strip()


def properties(unit, fields):
    return dict(
        line.split("=", 1)
        for line in command(CTL, "show", unit, "-p", fields).splitlines()
    )


def active_pid(unit):
    p = properties(unit, "MainPID,ActiveState")
    require(p["ActiveState"] == "active" and int(p["MainPID"]) > 0)
    return p["MainPID"]


def inspect_units():
    pid = active_pid(CSMS)
    for unit in (*UNITS, READER):
        active_pid(unit)
        p = properties(
            unit,
            "ExecStart,BoundBy,ConsistsOf,PropagatesStopTo,OnFailure,TriggeredBy,RequiredBy",
        )
        if unit != READER:
            require(str(DB) in p.pop("ExecStart"))
        else:
            p.pop("ExecStart")
        for relationship in p.values():
            require(set(relationship.split()) <= {*UNITS, READER})
    for action in ("start", "stop"):
        command("sudo", "-n", "-l", CTL, action, *UNITS)
    return pid


def cursors(path):
    with closing(source(path)) as conn:
        require(conn.execute("pragma journal_mode").fetchone() == ("delete",))
        return dict(conn.execute("select source_id,sequence from collector_cursors"))


def monotone(before, after):
    require(all(after.get(k, -1) >= v for k, v in before.items()))


def remaining(deadline):
    seconds = deadline - time.monotonic()
    require(seconds > 0)
    return seconds


@contextmanager
def offline(path, run, seconds):
    require(path == DB and path.is_file() and not path.is_symlink())
    require(re.fullmatch("[0-9]+-[0-9]+", run))
    require(shutil.disk_usage(path.parent).free > 4 * path.stat().st_size + 1024**3)
    pid = inspect_units()
    prior = cursors(path)
    timer = "abb-reports-recover-" + run
    # One-shot start-only rescue survives a disconnected runner or SIGKILL.
    command(
        "sudo",
        "-n",
        "/usr/bin/systemd-run",
        "--quiet",
        "--collect",
        "--unit=" + timer,
        "--on-active=" + str(seconds + 15) + "s",
        "--timer-property=AccuracySec=1s",
        CTL,
        "start",
        *UNITS,
    )
    require(command(CTL, "is-active", timer + ".timer") == "active")
    started = time.monotonic()
    deadline = started + seconds
    try:
        command("sudo", "-n", CTL, "stop", *UNITS, timeout=15)
        for unit in (*UNITS, READER):
            require(properties(unit, "ActiveState")["ActiveState"] == "inactive")
        require(active_pid(CSMS) == pid)
        require(
            not any(
                os.path.lexists(str(path) + ext) for ext in ("-journal", "-wal", "-shm")
            )
        )
        require(command(CTL, "is-active", timer + ".timer") == "active")
        frozen = cursors(path)
        monotone(prior, frozen)
        remaining(deadline)
        yield deadline
        require(cursors(path) == frozen)
        remaining(deadline)
    finally:
        # Never suppress start failures or cancel rescue until all are active.
        command("sudo", "-n", CTL, "start", *UNITS, timeout=30)
        for unit in (*UNITS, READER):
            active_pid(unit)
        command("sudo", "-n", CTL, "stop", timer + ".timer")
        require(active_pid(CSMS) == pid)
        monotone(prior, cursors(path))
        print(
            "Reports window seconds", round(time.monotonic() - started, 2), flush=True
        )


def offline_copy(db, snap, run, lineage, evidence):
    with offline(db, run, 120) as deadline:
        require(lineage.read_bytes() == evidence)
        with closing(source(db)) as src, closing(sqlite3.connect(snap)) as dst:

            def step(status, left, total):
                remaining(deadline)
                require(status in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE))

            src.backup(dst, pages=256, progress=step)
        require(lineage.read_bytes() == evidence and cursors(db) == cursors(snap))
        require(snap.stat().st_size == db.stat().st_size)


def csv_totals(release, deadline):
    # Only numeric aggregates cross the interpreter boundary.
    code = """
import csv,io,json,sys
from pathlib import Path
from ocpp_reports.charger_lineage import history,_load
from ocpp_reports.warehouse.charger_csv import charger_transactions,render_charger_csv
path=Path(sys.argv[1])
m=json.loads(Path(sys.argv[2]).read_bytes())
rows,label=charger_transactions(path,source_id=m["source_id"],charger_id=m["charge_point_id"],linked=history(path,_load(path)))
out=[]
for profile in ("vendor","vendor-csv"):
    text=render_charger_csv(rows,location=label,timezone="America/Mexico_City",profile=profile)
    records=list(csv.reader(io.StringIO(text)))[1:]
    added=[r for r in records if r[0].endswith(" [IOCharger historical]")]
    out.append([len(records),len(added),sum(int(r[6]) for r in added),all(not r[-1] for r in added)])
print(json.dumps(out))
"""
    stage = ROOT / "stage"
    sha = json.loads(private(stage / "request.json").read_bytes())["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", sha))
    return json.loads(
        command(
            str(release / "venv/bin/python3"),
            "-I",
            "-c",
            code,
            str(DB),
            str(stage / (sha + ".json")),
            timeout=min(10, remaining(deadline)),
        )
    )


def backup(db, dest, offline_run=None):
    require(db.is_file() and not db.is_symlink())
    require(shutil.disk_usage(dest.parent).free > 4 * db.stat().st_size + 1024**3)
    dest.mkdir(mode=0o700)
    snap = dest / "warehouse.sqlite"
    restored = dest / "restore.sqlite"
    lineage = db.with_name(db.name + ".lineage.json")
    evidence = lineage.read_bytes()
    write(dest / lineage.name, evidence)
    started = time.monotonic()

    def progress(status, left, total):
        require(time.monotonic() - started < 1200)

    if offline_run:
        offline_copy(db, snap, offline_run, lineage, evidence)
    else:
        with closing(source(db)) as src, closing(sqlite3.connect(snap)) as dst:
            src.backup(dst, pages=256, progress=progress, sleep=0.1)
    check_copy(snap)
    shutil.copyfile(snap, restored)
    write(dest / "restore.sqlite.lineage.json", evidence)
    check_copy(restored)
    require(
        checksum(dest / "restore.sqlite.lineage.json")
        == hashlib.sha256(evidence).hexdigest()
    )
    digest = checksum(snap)
    require(checksum(restored) == digest and lineage.read_bytes() == evidence)
    proof = dict(
        sha256=digest,
        size=snap.stat().st_size,
        verified=int(time.time()),
        lineage=hashlib.sha256(evidence).hexdigest(),
        restored=True,
        offline_delete=bool(offline_run),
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
    require(proof["workflow_sha"] == os.environ["BACKUP_ORIGIN"])
    require(private(folder / "warehouse.sqlite").stat().st_size == proof["size"])
    require(checksum(private(folder / "restore.sqlite")) == proof["sha256"])
    require(checksum(private(folder / "warehouse.sqlite")) == proof["sha256"])
    require(
        checksum(private(folder / "warehouse.sqlite.lineage.json")) == proof["lineage"]
    )
    require(
        checksum(private(folder / "restore.sqlite.lineage.json")) == proof["lineage"]
    )
    if fresh:
        require(0 <= time.time() - proof["verified"] <= 7200)
        require(checksum(db.with_name(db.name + ".lineage.json")) == proof["lineage"])
    return proof


def import_environment(token, action, proof, key, preview, seal=None):
    env = {"PATH": "/usr/bin:/bin", "REPORTS_HISTORY_TOKEN": token}
    if action in ("preflight", "import") and os.environ.get("OFFLINE") == "true":
        require(proof["offline_delete"] is True and proof["backup_run"] == key)
        require(0 <= time.time() - proof["verified"] <= 7200)
        require(proof["workflow_sha"] == os.environ["BACKUP_ORIGIN"])
        if action == "import":
            require(seal and re.fullmatch("[0-9a-f]{64}", seal))
            env["REPORTS_RUNNER_SEAL"] = seal
        env[
            "REPORTS_RUNNER_BACKUP"
            if action == "import"
            else "REPORTS_RUNNER_PREFLIGHT"
        ] = json.dumps(
            dict(run=key, workflow=proof["workflow_sha"], proof=proof, preview=preview)
        )
    return env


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

    seal = None

    def call(action, timeout=900, preflight=False):
        cmd = args + ["--action", action]
        if action != "preview":
            cmd += ["--preview", preview]
        result = subprocess.run(
            cmd,
            env=import_environment(
                token, "preflight" if preflight else action, proof, key, preview, seal
            ),
            capture_output=True,
            timeout=timeout,
        )
        require(result.returncode == 0)
        return json.loads(result.stdout)

    if op == "rollback":
        result = call(op)
    else:
        check = op == "import" and os.environ.get("OFFLINE") == "true"
        result = call("preview", preflight=check)
        if check:
            seal = result.pop("runner_seal")
            require(re.fullmatch("[0-9a-f]{64}", seal))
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
            if os.environ.get("OFFLINE") == "true":
                require(
                    proof["offline_delete"]
                    and request["counts"] == {"matched": 213, "new": 30, "held": 45}
                    and request["new_energy_wh"] == 1219450
                )
                baseline = [[213, 0, 0, True]] * 2
                expected = [[243, 30, 1219450, True]] * 2
                with offline(DB, run, 240) as deadline:
                    require(csv_totals(release, deadline) == baseline)
                    require(
                        call("preview", min(10, remaining(deadline)))["preview"]
                        == preview
                    )
                    require(remaining(deadline) > 30)
                    result = call("import", remaining(deadline) - 30)
                    try:
                        require(
                            result["action"] == "import"
                            and result["preview"] == preview
                            and result.get("runner_backup") == proof
                        )
                        require(csv_totals(release, deadline) == expected)
                    except Exception:
                        reversal = call("rollback", min(12, remaining(deadline)))
                        write(ROOT / (run + ".reversed"), json.dumps(reversal).encode())
                        require(csv_totals(release, deadline) == baseline)
                        raise
                result["verified_csv"] = expected
            else:
                require(not proof.get("offline_delete"))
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
        proof = backup(
            DB, ROOT / run, run if os.environ.get("OFFLINE") == "true" else None
        )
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
