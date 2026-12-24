"""Offline reconciliation of reviewed JSONL exports. No journal or service access."""
import argparse
from contextlib import closing
from dataclasses import astuple
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from . import fault_retention as recorder
from .logs import sanitize

MAX_LINE = 128 * 1024
MAX_SEGMENT = 16 * 1024 * 1024
MAX_ROWS = recorder.MAX_RECORDS
COLUMNS = "key,epoch_us,boot,unit,kind,detail"


class Invalid(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Invalid(reason)


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def reject_constant(_):
    raise ValueError


def parse(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                      parse_constant=reject_constant)


def positive(value):
    return type(value) is int and 0 < value < 2**63


def manifest(path, pin):
    require(path.is_file() and path.stat().st_size <= 1024 * 1024, "invalid_manifest")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == pin, "manifest_digest")
    data = parse(raw)
    parts = data["segments"]
    require(data["node"] == recorder.NODE and isinstance(parts, list) and
            0 < len(parts) == data["segment_count"] and positive(data["records"]),
            "incomplete_inventory")
    offset = 0
    hashes = set()
    for part in parts:
        require(part["offset"] == offset and positive(part["records"]) and
                positive(part["min_us"]) and positive(part["max_us"]) and
                re.fullmatch("[0-9a-f]{64}", part["sha256"]) and
                part["sha256"] not in hashes, "invalid_segment_inventory")
        hashes.add(part["sha256"])
        offset += part["records"]
    require(offset == data["records"], "record_gap")
    return parts


def decode(raw):
    if len(raw) > MAX_LINE or not raw.endswith(b"\n"):
        raise ValueError
    entry = parse(raw)
    if not isinstance(entry, dict):
        raise ValueError
    for key in ("MESSAGE", "_BOOT_ID", "__CURSOR"):
        if not isinstance(entry.get(key), str) or not entry[key]:
            raise ValueError
    entry["MESSAGE"].encode("utf-8")
    for key in recorder.FIELDS.split(","):
        if key in entry and key != "PRIORITY" and not isinstance(entry[key], str):
            raise ValueError
    if not re.fullmatch("[a-f0-9]{32}", entry["_BOOT_ID"]):
        raise ValueError
    for value in (entry["__REALTIME_TIMESTAMP"], entry.get("PRIORITY", 7)):
        if type(value) not in (str, int) or not re.fullmatch("[0-9]+", str(value)):
            raise ValueError
    ts = int(entry["__REALTIME_TIMESTAMP"])
    if not positive(ts) or int(entry.get("PRIORITY", 7)) > 7:
        raise ValueError
    return ts, recorder.digest(entry["__CURSOR"]), recorder.classify(entry)


def clean(fault):
    key, ts, boot, unit, kind, detail = astuple(fault)
    return (key, ts, boot, recorder.bounded(sanitize(unit), 160), kind,
            recorder.bounded(sanitize(detail), recorder.MAX_MESSAGE_BYTES))


def readonly(path):
    require(path.is_file() and path.stat().st_size > 0, "missing_database")
    # Only closed snapshots. Never ignore pending recovery or create WAL sidecars.
    for suffix in ("-wal", "-shm", "-journal"):
        require(not Path(str(path) + suffix).exists(), "database_not_offline")
    return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)


def integrity(db):
    require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "sqlite_integrity")


def events_digest(rows):
    digest = hashlib.sha256()
    for key in sorted(rows):
        digest.update(json.dumps(rows[key], separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def inspect_store(path, report):
    with closing(readonly(path)) as db:
        integrity(db)
        cap = db.execute("SELECT dropped,cutoff_us,cutoff_key FROM capacity WHERE id=1").fetchone()
        report["live_capacity_dropped"], ts, key = cap or (0, 0, "")
        require(db.execute("SELECT count(*) FROM faults").fetchone()[0] <= recorder.MAX_RECORDS,
                "snapshot_capacity")
        rows = {row[0]: clean(recorder.Fault(*row))
                for row in db.execute(f"SELECT {COLUMNS} FROM faults")}
        report.update(live_integrity="ok", live_rows=len(rows))
        return rows, (ts, key)


def inspect_archive(path, pin, report):
    if not path.exists():
        report["archive_integrity"] = "absent"
        return {}, 0
    with closing(readonly(path)) as db:
        integrity(db)
        source, done = db.execute("SELECT source,done FROM checkpoint WHERE id=1").fetchone()
        require(source == pin, "checkpoint_source")
        require(db.execute("SELECT count(*) FROM history").fetchone()[0] <= MAX_ROWS,
                "archive_capacity")
        rows = {row[0]: row for row in db.execute(f"SELECT {COLUMNS} FROM history")}
        report.update(archive_integrity="ok", checkpoint=done, archive_rows=len(rows))
        return rows, done


def scan(path, part, stats):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_SEGMENT,
            "missing_or_oversized_segment")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for raw in stream:
            digest.update(raw)
            stats["records"] += 1
            try:
                ts, cursor, events = decode(raw)
            except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
                stats["invalid"] += 1
                continue
            stats.setdefault("first_cursor_digest", cursor)
            stats["last_cursor_digest"] = cursor
            stats["min_us"] = min(stats.get("min_us", ts), ts)
            stats["max_us"] = max(stats.get("max_us", ts), ts)
            stats["classified"] += len(events)
            if not events:
                stats["unclassified"] += 1
            yield from events
    stats["sha256"] = digest.hexdigest()
    stats["verified"] = not stats["invalid"] and all(
        stats.get(key) == part[key] for key in ("records", "min_us", "max_us", "sha256"))


def reconcile(parts, directory, live, floor, archived, done, report):
    expected = {}
    ends = []
    for number, part in enumerate(parts, 1):
        stats = dict(segment=number, records=0, classified=0, invalid=0,
                     unclassified=0, verified=False)
        report["segments"].append(stats)
        for event in scan(directory / f"{number:06}.jsonl", part, stats):
            row = clean(event)
            if event.key in expected:
                report["duplicates"] += 1
                if expected[event.key] != row:
                    report["conflicts"] += 1
                continue
            require(len(expected) < 4 * MAX_ROWS, "analysis_capacity")
            expected[event.key] = row
            if event.key in live:
                report["already_live"] += 1
                if live[event.key] != row:
                    report["conflicts"] += 1
            elif event.epoch_us < report["expiry_us"]:
                report["expired_missing"] += 1
            elif (event.epoch_us, event.key) <= floor:
                report["below_capacity_floor"] += 1
            if event.key in archived and archived[event.key] != row:
                report["conflicts"] += 1
        ends.append(len(expected))
    for key in ("records", "classified", "invalid", "unclassified"):
        report[key] = sum(s[key] for s in report["segments"])
    report.update(unique=len(expected), missing_live=len(expected) - report["already_live"],
                  pending=len(expected.keys() - archived.keys()),
                  over_capacity=max(0, len(expected) - MAX_ROWS))
    report["live_sha256"] = events_digest(live)
    report["events_sha256"] = events_digest(expected)
    report["archive_sha256"] = events_digest(archived)
    require(all(s["verified"] for s in report["segments"]), "unverified_segment")
    require(0 <= done <= len(parts) and list_prefix_matches(expected, archived, ends, done),
            "checkpoint_mismatch")
    require(not report["conflicts"], "identity_conflict")
    require(not report["over_capacity"], "archive_capacity")
    return list(expected.values()), ends


def list_prefix_matches(expected, archived, ends, done):
    size = ends[done - 1] if done else 0
    return len(archived) == size and set(list(expected)[:size]) == archived.keys()


def write_archive(path, pin, rows, ends, done, report):
    if done == len(ends):
        return
    new = not path.exists()
    if new:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        page = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={recorder.MAX_BYTES // page}")
        if new:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE history(key TEXT PRIMARY KEY, epoch_us INTEGER, "
                           "boot TEXT, unit TEXT, kind TEXT, detail TEXT)")
                db.execute("CREATE TABLE checkpoint(id INTEGER PRIMARY KEY, source TEXT, done INTEGER)")
                db.execute("INSERT INTO checkpoint VALUES(1,?,0)", (pin,))
        start = ends[done - 1] if done else 0
        for index in range(done, len(ends)):
            end = ends[index]
            with db:
                changed = db.execute("UPDATE checkpoint SET done=? WHERE id=1 AND source=? AND done=?",
                                     (index + 1, pin, index))
                require(changed.rowcount == 1, "checkpoint_changed")
                db.executemany("INSERT INTO history VALUES(?,?,?,?,?,?)", rows[start:end])
            report["imported"] += end - start
            report["pending"] -= end - start
            report["checkpoint"] = index + 1
            start = end


def run(mode, inventory, pin, snapshot, archive):
    report = dict(mode=mode, coverage_scope="pinned_export", source_sha256=pin if re.fullmatch("[0-9a-f]{64}", pin) else None,
                  segments=[], coverage_complete=False, imported=0, checkpoint=0,
                  duplicates=0, conflicts=0, already_live=0, expired_missing=0,
                  below_capacity_floor=0, expiry_us=int((time.time()-recorder.DAYS*86400)*1e6))
    try:
        require(mode in ("plan", "import", "verify"), "mode")
        inventory, snapshot, archive = map(Path.absolute, (inventory, snapshot, archive))
        require(not archive.is_symlink() and archive.suffix == ".sqlite3" and
                archive.parent.resolve() != inventory.parent.resolve() and
                archive.resolve() != snapshot.resolve(), "unsafe_destination")
        parts = manifest(inventory, pin)
        report.update(expected_segments=len(parts), expected_records=sum(p["records"] for p in parts),
                      min_us=min(p["min_us"] for p in parts), max_us=max(p["max_us"] for p in parts))
        live, floor = inspect_store(snapshot, report)
        archived, done = inspect_archive(archive, pin, report)
        rows, ends = reconcile(parts, inventory.parent, live, floor, archived, done, report)
        if mode == "import":
            write_archive(archive, pin, rows, ends, done, report)
            saved, position = inspect_archive(archive, pin, report)
            report["archive_sha256"] = events_digest(saved)
            require(position == len(parts) and report["events_sha256"] == report["archive_sha256"],
                    "readback_failed")
        if mode == "verify":
            require(done == len(parts) and report["pending"] == 0 and
                    report["events_sha256"] == report["archive_sha256"], "incomplete_archive")
            require(not report["live_capacity_dropped"] and not report["below_capacity_floor"],
                    "live_capacity_loss")
            report["coverage_complete"] = True
    except Invalid as error:
        report["error"] = str(error)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, sqlite3.Error):
        report["error"] = "invalid_input_or_storage_failure"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "import", "verify"), nargs="?", default="plan")
    for name in ("inventory", "snapshot", "archive"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--pin", required=True)
    result = run(**vars(parser.parse_args()))
    print(json.dumps(result, sort_keys=True))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
