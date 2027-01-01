"""Local broker receipt retention. No remote protocol or admission changes."""
import argparse
import base64
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat

from . import mcp_deployment_broker as broker


def require(ok):
    if not ok:
        raise ValueError("receipt archive refused")


def unique(items):
    row = dict(items)
    require(len(row) == len(items))
    return row


def private(path):
    broker._trusted(path)
    info = path.lstat()
    require(info.st_uid == os.geteuid() and info.st_nlink == 1
            and not info.st_mode & 0o077)
    return info


def read(path, limit=65536):
    info = private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(os.path.samestat(info, os.fstat(fd)) and info.st_size <= limit)
        data = stream.read(limit + 1)
        require(len(data) == info.st_size and os.path.samestat(path.lstat(), info)
                and path.lstat().st_ctime_ns == info.st_ctime_ns)
    return data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def parse(raw, rid):
    receipt = json.loads(raw, object_pairs_hook=unique)
    require(type(receipt) is dict and receipt.get("request_id") == rid
            and re.fullmatch("[a-zA-Z0-9_-]{1,96}", receipt["application"])
            and re.fullmatch("[0-9a-f]{40}", receipt["revision"])
            and re.fullmatch("[0-9a-f]{64}", receipt["declaration_sha256"]))
    return receipt


def eligible(row):
    fields = {"application", "request_id", "revision", "declaration_sha256",
              "started_at", "worker_at", "activation_at", "verification_at",
              "observed_at", "outcome_at", "finished_at", "installed_revision",
              "health", "mutated", "state", "exit_code", "phase", "cleanup_verified", "launcher_uid"}
    # Conservative first version: only a completed successful publication with
    # positive kernel cleanup and verified matching installed revision.
    return (row.keys() <= fields
            and ("launcher_uid" not in row or broker.evidence._launcher_uid(row["launcher_uid"]) is not None)
            and row.get("phase") == "terminal"
            and row.get("state") == "succeeded" and row.get("cleanup_verified") is True
            and row.get("installed_revision") == row["revision"]
            and row.get("health") is True and type(row.get("exit_code")) is int
            and row["exit_code"] == 0 and broker.evidence._time(row.get("finished_at")) is not None)


def marker(row, digest):
    return {**{key: row[key] for key in ("request_id", "application", "revision",
            "declaration_sha256", "state", "phase", "cleanup_verified", "exit_code",
            "finished_at")}, "archive_sha256": digest}


def archived(path, stub):
    data = read(path, 100000)
    audit = json.loads(data, object_pairs_hook=unique)
    raw = base64.b64decode(audit["original"], validate=True)
    row = parse(raw, stub["request_id"])
    require(eligible(row) and audit["digest"] == sha(raw)
            and marker(row, sha(raw)) == stub)
    return row, audit


def lookup(state, stub):
    rid = stub["request_id"]
    broker._request_path(rid, state)
    return archived(state / ("archive-" + rid + ".json"), stub)[0]


def lock(stack, path):
    info = private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stack.callback(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    require(os.path.samestat(os.fstat(fd), info))
    return lambda: require(os.path.samestat(private(path), info))


def preview_digest(state, row, preview):
    rid = row["request_id"]
    status = read(broker._receipt_path(row["application"], state))
    current = json.loads(status,
                         object_pairs_hook=unique)
    require(current["application"] == row["application"]
            and current["request_id"] != rid and eligible(current)
            and broker.evidence._time(current["finished_at"]) > broker.evidence._time(row["finished_at"]))
    broker._request_path(current["request_id"], state)
    plan = dict(**preview, current_sha256=sha(status),
                node=os.uname().nodename, boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                uid=os.geteuid(), directory=[state.stat().st_dev, state.stat().st_ino])
    return sha(json.dumps(plan, sort_keys=True).encode())


def operate(state, jobs, rid, consent=None):
    path = broker._request_path(rid, state)
    broker._private_state(state)
    raw = read(path)
    row = parse(raw, rid)
    if "archive_sha256" in row:
        lookup(state, row)
        return dict(request_id=rid, status="archived", digest=row["archive_sha256"])
    preview = dict(request_id=rid, application=row["application"], state=row["state"],
                   digest=sha(raw), eligible=eligible(row))
    if not preview["eligible"]:
        require(consent is None)
        return preview
    require(preview["eligible"])
    if consent is None:
        return dict(**preview, consent_sha256=preview_digest(state, row, preview))
    archive = state / ("archive-" + rid + ".json")
    with ExitStack() as stack:
        fence = stack.enter_context(broker._transition_scope(state, exclusive=True))
        checks = [lock(stack, state / broker.LOCK_NAME),
                  lock(stack, state / (".request-lock-" + path.stem))]
        if broker.canary_deploy.local():
            home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
            checks.append(lock(stack, home / ".local/state/gway-remote/deploy.lock"))
        jobs._validate_dir()
        identity = private(jobs.path)
        db = stack.enter_context(closing(sqlite3.connect(
            jobs.path.as_uri() + "?mode=rw", uri=True, timeout=0)))
        # Same admission serialization as accept(). Never create, migrate,
        # freeze or thaw the ledger. Closing the connection rolls back.
        db.execute("BEGIN IMMEDIATE")
        require(not db.execute("SELECT 1 FROM job_admission_gate").fetchone()
                and jobs._executor_idle(db))

        def recheck():
            fence()
            for check in checks:
                check()
            require(db.in_transaction and os.path.samestat(identity, private(jobs.path))
                    and not broker.cleanup_outstanding(state) and read(path) == raw)
            return preview_digest(state, row, preview)

        pin = recheck()
        require(consent == pin)
        stub = marker(row, sha(raw))
        if not os.path.lexists(archive):
            broker._write_receipt(archive, dict(digest=sha(raw), consent_sha256=pin,
                uid=os.geteuid(), node=os.uname().nodename, at=datetime.now(timezone.utc).isoformat(),
                original=base64.b64encode(raw).decode("ascii")))
        original, audit = archived(archive, stub)
        require(original == row and audit["consent_sha256"] == pin and recheck() == pin)
        # Single commit point. Keep the request ID occupied even for old clients.
        broker._write_receipt(path, stub)
        return dict(request_id=rid, status="archived", digest=sha(raw))


def main(argv):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=["preview", "archive"])
    parser.add_argument("request_id")
    parser.add_argument("--confirm-sha256")
    args = parser.parse_args(argv)
    if ((args.action == "preview" and args.confirm_sha256 is not None)
            or (args.action == "archive" and not re.fullmatch("[0-9a-f]{64}", args.confirm_sha256 or ""))):
        parser.error("archive requires the exact preview digest")
    try:
        broker._require_current_package()
        jobs = broker.Jobs()
        state = broker.STATE_DIR
        plan = operate(state, jobs, args.request_id)
        if plan.get("eligible") and args.action == "archive":
            plan = operate(state, jobs, args.request_id, args.confirm_sha256)
        print(json.dumps(plan, sort_keys=True))
        return 0 if plan.get("eligible") or plan.get("status") == "archived" else 3
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error):
        print(json.dumps({"status": "refused"}))
        return 3

