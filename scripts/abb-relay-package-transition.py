#!/usr/bin/env python3
"""Owner-local, package-only transition for the existing ABB receiver."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import socket
import sqlite3
import stat
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = Path("/opt/gway-remote")
NOTIFY = Path("/var/lib/gway-abb-notification-cli.json")
RECEIPT = Path("/var/lib/gway-abb-csms-relay-transition.json")
LEDGER = Path("/var/lib/gway-remote-exec-ubuntu/jobs.sqlite3")
DIGEST = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
OLD_LAYOUT = ".package-releases/{}/gway_remote"


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=15).stdout


def require_root_path(path, kind, mode=None, *, uid=0):
    info = path.lstat()
    if (not kind(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022
            or (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
        raise ValueError("unsafe managed path: " + path.name)
    return info


def read_receipt(path):
    require_root_path(path, stat.S_ISREG, 0o600)
    if path.stat().st_size > 8192:
        raise ValueError("receipt unexpectedly large")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid receipt")
    return data


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def set_receipt(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as report:
        tmp = Path(report.name)
        try:
            json.dump(data, report, sort_keys=True)
            report.flush()
            os.fsync(report.fileno())
            os.replace(tmp, path)
            sync_directory(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def read_pointer(root):
    require_root_path(root, stat.S_ISDIR)
    require_root_path(root / ".package-releases", stat.S_ISDIR)
    p = root / "gway_remote"
    if p.lstat().st_uid != 0 or not p.is_symlink():
        raise ValueError("unmanaged receiver package pointer")
    resolved = os.readlink(p)
    if not re.fullmatch(r"\.package-releases/[0-9a-f]{64}/gway_remote", resolved):
        raise ValueError("unexpected receiver package pointer")
    require_root_path((root / resolved).parent, stat.S_ISDIR)
    require_root_path(root / resolved, stat.S_ISDIR)
    return resolved


def replace_pointer(root, current, previous):
    if read_pointer(root) != current:
        raise ValueError("receiver moved during transition")
    require_root_path((root / previous).parent, stat.S_ISDIR)
    require_root_path(root / previous, stat.S_ISDIR)
    pending = root / ".gway_remote.next"
    pending.symlink_to(previous)
    try:
        os.replace(pending, root / "gway_remote")
        sync_directory(root)
    finally:
        pending.unlink(missing_ok=True)


@contextmanager
def idle_ledger(path, uid, *, exclusive):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
            or info.st_mode & 0o022 or path.parent.is_symlink()
            or path.parent.stat().st_uid != uid):
        raise ValueError("unexpected existing job ledger")
    db = sqlite3.connect(path.as_uri() + ("?mode=rw" if exclusive else "?mode=ro"),
                         uri=True, timeout=0)
    try:
        if exclusive:
            db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
            raise ValueError("relay has queued or running jobs")
        yield
    finally:
        db.close()


def live_fingerprint():
    value = run("/usr/bin/systemctl", "show", "ocpp-csms.service",
                "-p", "ActiveState", "-p", "MainPID", "-p", "ExecMainStartTimestampMonotonic")
    if ("ActiveState=active" not in value.splitlines()
            or not re.search(r"(?m)^MainPID=[1-9][0-9]*$", value)
            or not re.search(r"(?m)^ExecMainStartTimestampMonotonic=[1-9][0-9]*$", value)):
        raise ValueError("CSMS writer baseline not stable")
    return value


def reconcile(root, receipt_path, receipt, *, apply, rollback, installer, postcheck):
    prior, target = receipt["previous"], receipt["target"]
    current = read_pointer(root)
    marker = read_receipt(receipt_path) if os.path.lexists(receipt_path) else None
    if marker and any(marker.get(k) != v for k, v in receipt.items()):
        raise ValueError("unexpected transition receipt; reconcile manually")
    state = marker["state"] if marker else None
    if state not in (None, "complete", "rolled_back"):
        raise ValueError("unfinished transition; reconcile manually")
    if rollback:
        if current != target or state != "complete":
            raise ValueError("rollback requires exact completed target")
        set_receipt(receipt_path, dict(receipt, state="rollback_pending"))
        try:
            replace_pointer(root, target, prior)
            postcheck(prior)
        except Exception:
            if read_pointer(root) == prior:
                replace_pointer(root, prior, target)
            raise
        set_receipt(receipt_path, dict(receipt, state="rolled_back"))
        return "rolled_back"
    if current == target and state == "complete":
        postcheck(target)
        return "verified"
    if current != prior:
        raise ValueError("live package is not the independently attested previous package")
    if not apply:
        return "planned"
    set_receipt(receipt_path, dict(receipt, state="pending"))
    try:
        installer()
        postcheck(target)
    except Exception:
        if read_pointer(root) == target:
            replace_pointer(root, target, prior)
        raise
    set_receipt(receipt_path, dict(receipt, state="complete"))
    return "applied"


def main():
    import pwd
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--expected-revision", required=True)
    p.add_argument("--previous-package-sha256", required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    args = p.parse_args()
    if os.geteuid() != 0 or socket.gethostname().split(".", 1)[0] != "ocpp-abb-1":
        p.error("local root on ocpp-abb-1 required")
    if not SHA.fullmatch(args.expected_revision) or not DIGEST.fullmatch(args.previous_package_sha256):
        p.error("exact source revision and previous package digest required")
    source = HERE.parent
    for directory in (HERE, source, *source.parents):
        require_root_path(directory, stat.S_ISDIR)
    if run("/usr/bin/git", "-C", str(source), "rev-parse", "HEAD").strip() != args.expected_revision:
        p.error("checkout is not the reviewed release")
    if run("/usr/bin/git", "-C", str(source), "status", "--porcelain", "--untracked-files=all").strip():
        p.error("root-owned checkout must be clean")
    prior = OLD_LAYOUT.format(args.previous_package_sha256)
    note = read_receipt(NOTIFY)
    if (note.get("state") != "complete" or note.get("package") != str(ROOT / prior)
            or not DIGEST.fullmatch(str(note.get("cli_sha256", "")))):
        p.error("original notification install receipt does not bind the previous receiver")
    cli = Path("/usr/local/bin/gway-remote")
    require_root_path(cli, stat.S_ISREG, 0o755)
    if hashlib.sha256(cli.read_bytes()).hexdigest() != note["cli_sha256"]:
        p.error("notification CLI does not match original receipt")
    package = runpy.run_path(str(HERE / "install-package-archive.py"))
    expected = hashlib.sha256(package["_archive"](source)).hexdigest()
    target = OLD_LAYOUT.format(expected)
    if target == prior:
        p.error("expected package is already the previous package")
    require_root_path(ROOT, stat.S_ISDIR)
    changes = args.apply or args.rollback
    switch_lock = None
    try:
        if changes:
            switch_lock = os.open(ROOT / ".abb-csms-receiver.lock",
                                  os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            info = os.fstat(switch_lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
                p.error("unsafe transition lock")
            fcntl.flock(switch_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with idle_ledger(LEDGER, pwd.getpwnam("ubuntu").pw_uid, exclusive=changes):
            before = live_fingerprint()
            policy = ("/usr/bin/python3", str(HERE / "verify-exec-relay-policy.py"), "--user", "ubuntu")
            run(*policy)
            def postcheck(want):
                if read_pointer(ROOT) != want or live_fingerprint() != before:
                    raise ValueError("receiver or charging service did not converge")
                run(*policy)
                if read_receipt(NOTIFY) != note:
                    raise ValueError("notification receipt changed during transition")
            def install():
                def verify_candidate():
                    package_dir = ROOT / target
                    require_root_path(package_dir, stat.S_ISDIR)
                    subprocess.run(
                        ["/usr/bin/python3", "-B", "-c", "import gway_remote.node_exec_protocol"],
                        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(package_dir.parent)},
                        cwd="/", check=True, capture_output=True, timeout=15,
                        user="ubuntu", group=pwd.getpwnam("ubuntu").pw_gid, extra_groups=[],
                    )
                result = package["install"](source, ROOT, before_activate=verify_candidate)
                if result["sha256"] != expected:
                    raise ValueError("unexpected package archive")
            record = {"revision": args.expected_revision, "previous": prior, "target": target}
            print(json.dumps({"state": reconcile(ROOT, RECEIPT, record, apply=args.apply,
                  rollback=args.rollback, installer=install, postcheck=postcheck),
                  "package_sha256": expected}, sort_keys=True))
    finally:
        if switch_lock is not None:
            os.close(switch_lock)


if __name__ == "__main__":
    main()
