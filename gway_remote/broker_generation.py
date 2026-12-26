"""Local administrative revocation of one *unclaimed* deployment generation.

The original wire protocol already requires a request lock and a fresh
accepted state under that lock. A permanent uncertain claim is understood
by existing workers, including delayed workers pinned to an older release.
Neither this module nor its audit is a source of maintenance evidence.
"""
import argparse
import base64
from contextlib import ExitStack, contextmanager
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


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)
    return hashlib.sha256((raw + "\n").encode("ascii")).hexdigest()


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique)

def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def existing_jobs(expected, *args, **kwargs):
    from .node_exec_worker import Jobs

    class ExistingJobs(Jobs):
        @contextmanager
        def connection(self, *, observe=False):
            # No creation, migration, recovery or capacity publication.
            require(not observe)
            self._validate_dir()
            require(identity(self.path) == expected)
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=1)
            try:
                require(identity(self.path) == expected)
                db.row_factory = sqlite3.Row
                require(db.execute("SELECT 1 FROM gway_exec_schema_stamp,pragma_schema_version "
                                 "WHERE namespace='node_jobs' AND revision=3 AND cookie=schema_version").fetchone())
                with db:
                    yield db
            finally:
                db.close()

    return ExistingJobs(*args, **kwargs)


def require(ok):
    if not ok:
        raise ValueError("generation unavailable")


def identity(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1 and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077)
    return info.st_dev, info.st_ino


def read(path):
    expected = identity(path)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(expected == (info.st_dev, info.st_ino) and 0 < info.st_size <= 16384)
        raw = stream.read(16385)
        require(len(raw) == info.st_size and identity(path) == expected
                and path.lstat().st_ctime_ns == info.st_ctime_ns)
        return raw


def queued(raw, rid):
    row = parse(raw)
    require(set(row) == {"request_id", "application", "state", "phase", "mutated",
                         "revision", "declaration_sha256", "started_at"}
            and row["request_id"] == rid and row["state"] == "accepted"
            and row["phase"] == "queued" and row["mutated"] is False
            and broker.evidence._time(row["started_at"]) is not None
            and re.fullmatch("[a-z][a-z0-9_]{1,39}", row["application"])
            and re.fullmatch("[0-9a-f]{40}", row["revision"])
            and re.fullmatch("[0-9a-f]{64}", row["declaration_sha256"]))
    return row


def describe(state, rid, raw):
    row = queued(raw, rid)
    info = state.lstat()
    generation = hashlib.sha256(raw).hexdigest()
    return dict(request_id=rid, application=row["application"], revision=row["revision"],
                generation=generation, node=os.uname().nodename, boot=boot(),
                uid=os.geteuid(), directory=[info.st_dev, info.st_ino],
                action="revoke-queued-claim-v1")


def checked_original(record, rid):
    audit = record["revocation"]
    raw = base64.b64decode(audit["original"], validate=True)
    prior = queued(raw, rid)
    plan = audit["plan"]
    require(plan["generation"] == hashlib.sha256(raw).hexdigest()
            and plan["request_id"] == rid and plan["application"] == prior["application"]
            and plan["revision"] == prior["revision"] and digest(plan) == audit["approval"]
            and record == dict(prior, state="uncertain", phase="revoked", mutated=None,
                               recorded_state="accepted", revocation=audit))
    return raw


def preview(state, rid):
    broker._private_state(state)
    path = broker._request_path(rid, state)
    raw = read(path)
    row = parse(raw)
    if "revocation" in row:
        checked_original(row, rid)
        return dict(request_id=rid, status="revoked", outcome="unknown")
    plan = describe(state, rid, raw)
    return dict(plan, approval=digest(plan))


def hold(stack, path, create=False):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    expected = info.st_dev, info.st_ino
    require(identity(path) == expected)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return lambda: require(identity(path) == expected)


def revoke(state, jobs, rid, approval, operator_lock):
    """CAS the exact queued generation. Never consumes a backup lease."""
    path = broker._request_path(rid, state)
    plan = preview(state, rid)
    if plan.get("status") == "revoked":
        return plan
    require(plan["approval"] == approval)
    with ExitStack() as stack:
        guard = stack.enter_context(broker._transition_scope(state, exclusive=True))
        checks = [hold(stack, operator_lock), hold(stack, state / broker.LOCK_NAME)]
        ledger = identity(jobs.path)
        active = existing_jobs(ledger, jobs.path, max_active=jobs.max_active)
        db = stack.enter_context(active.connection())
        db.execute("BEGIN IMMEDIATE")
        require(not db.execute("SELECT 1 FROM job_admission_gate").fetchone()
                and active._executor_idle(db))
        # May not yet exist when the manager has queued a worker. Use the
        # worker's own permanent inode, never unlink or substitute a lock.
        checks.append(hold(stack, state / (".request-lock-" + path.stem), create=True))
        raw = read(path)
        claim = describe(state, rid, raw)
        require(digest(claim) == approval and not os.path.lexists(state / broker.PENDING))
        status = broker._receipt_path(claim["application"], state)
        if os.path.lexists(status):
            current = parse(read(status))
            require(current["application"] == claim["application"]
                    and current["request_id"] != rid and current["state"] in ("succeeded", "failed")
                    and not current.get("cleanup_pending"))
        audit = dict(original=base64.b64encode(raw).decode("ascii"), plan=claim,
                     approval=approval, at=datetime.now(timezone.utc).isoformat())
        # One fsync + atomic replacement commits the original and revocation
        # together. Never claim a finish time, runner result or cleanup.
        record = dict(queued(raw, rid), state="uncertain", phase="revoked",
                      mutated=None, recorded_state="accepted", revocation=audit)
        require(len(json.dumps(record).encode()) <= 16384 and checked_original(record, rid) == raw)
        guard()
        for check in checks:
            check()
        require(identity(jobs.path) == ledger and db.in_transaction and read(path) == raw
                and not os.path.lexists(state / broker.PENDING))
        broker._write_receipt(path, record)
        require(checked_original(parse(read(path)), rid) == raw)
        return preview(state, rid)


def main(argv):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("preview", "revoke"))
    parser.add_argument("request_id")
    parser.add_argument("--confirm-sha256")
    args = parser.parse_args(argv)
    try:
        require((args.action == "preview") == (args.confirm_sha256 is None))
        if args.action == "preview":
            result = preview(broker.STATE_DIR, args.request_id)
        else:
            require(re.fullmatch("[0-9a-f]{64}", args.confirm_sha256))
            broker._require_current_package()
            home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
            result = revoke(broker.STATE_DIR, broker.Jobs(), args.request_id,
                            args.confirm_sha256, home / ".local/state/gway-remote/deploy.lock")
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error):
        print('{"status":"refused-or-unconfirmed"}')
        return 3

