#!/usr/bin/python3
"""Stage only ABB deployment declarations, without installing either product."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import tempfile
import fcntl

APPS = {"arthexis": "arthexis", "ocpp_reports": "ocpp-reports"}
ROOT = Path("/opt/gway-abb-deploy")
POLICY = Path("/etc/gway-remote/abb-deployments.json")
RECEIPTS = Path("/var/lib/gway-mcp-deploy")
SOURCE = Path(__file__).resolve().parent.parent
SHA = re.compile(r"[a-f0-9]{40}")


def require_dir(path, uid=0, mode=None):
    s = path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid != uid or s.st_mode & 0o022
            or (mode is not None and stat.S_IMODE(s.st_mode) != mode)):
        raise RuntimeError("untrusted directory: " + str(path))


def mkdir(path, mode=0o755, uid=0, gid=0):
    if not os.path.lexists(path):
        path.mkdir(mode=mode)
        os.chown(path, uid, gid)
    require_dir(path, uid, mode)


def read_root_file(path, mode=None):
    s = path.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022
            or (mode is not None and stat.S_IMODE(s.st_mode) != mode)):
        raise RuntimeError("untrusted file: " + str(path))
    return path.read_bytes()


def atomic(path, content, mode, *, replace=False):
    if os.path.lexists(path):
        previous = read_root_file(path, mode)
        if previous == content:
            return
        if not replace:
            raise RuntimeError("existing pinned recipe differs; review required")
    fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def rendered(template, app, revision):
    if app not in APPS or type(revision) is not str or not SHA.fullmatch(revision):
        raise ValueError("invalid application/revision")
    return template.replace(b"@APP@", APPS[app].encode()).replace(b"@REVISION@", revision.encode())


def read_failed_receipt(request_id, revision, owner_uid):
    if type(request_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("invalid failed request ID")
    require_dir(RECEIPTS, owner_uid, 0o700)
    path = RECEIPTS / ("request-" + request_id + ".json")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 8192):
            raise PermissionError("untrusted failed deployment receipt")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ValueError("oversized deployment receipt")
        row = json.loads(raw)
    finally:
        os.close(fd)
    if (type(row) is not dict or row.get("application") != "arthexis"
            or row.get("request_id") != request_id or row.get("revision") != revision
            or row.get("state") != "failed" or row.get("cleanup_verified") is not True
            or type(row.get("exit_code")) is not int or row["exit_code"] == 0
            or not row.get("finished_at")):
        raise PermissionError("retry requires exact terminal failure with verified cleanup")
    return row


def replace_failed_playbook(checkout, content, request_id):
    """Preserve the original immutable recipe before replacing only its playbook."""
    path = checkout / "arthexis.yml"
    archive = checkout / (".failed-" + request_id + ".arthexis.yml")
    previous = read_root_file(path, 0o644)
    if previous == content:
        if os.path.lexists(archive):
            read_root_file(archive, 0o644)
        return
    if os.path.lexists(archive) and read_root_file(archive, 0o644) != previous:
        raise RuntimeError("failed recipe archive differs; review required")
    atomic(archive, previous, 0o644)
    atomic(path, content, 0o644, replace=True)


def stage(pins, *, apply, preserve_reports=False, preserve_arthexis=False, retry_failed_request=None):
    if set(pins) != set(APPS) or any(not SHA.fullmatch(sha) for sha in pins.values()):
        raise ValueError("two exact application pins required")
    if preserve_reports and preserve_arthexis:
        raise ValueError("cannot preserve both application recipes")
    if retry_failed_request is not None and not preserve_reports:
        raise ValueError("retry must preserve Reports")
    if preserve_reports:
        import sys
        sys.path.insert(0, str(SOURCE))
        from gway_remote.abb_deployment_policy import resolve
        installed = json.loads(read_root_file(POLICY))
        if (installed.get("schema") != 1 or set(installed.get("applications", {})) != set(APPS)
                or installed["applications"]["ocpp_reports"] != pins["ocpp_reports"]):
            raise RuntimeError("Reports policy changed; refusing Arthexis-only update")
        if resolve("ocpp_reports")["revision"] != pins["ocpp_reports"]:
            raise RuntimeError("Reports recipe changed")
        if retry_failed_request is not None:
            if installed["applications"].get("arthexis") != pins["arthexis"]:
                raise RuntimeError("retry revision is not the staged Arthexis pin")
            read_failed_receipt(retry_failed_request, pins["arthexis"], pwd.getpwnam("ubuntu").pw_uid)
            child = hashlib.sha256(("arthexis-main-retry-v1:" + pins["arthexis"] + ":" +
                                    retry_failed_request).encode()).hexdigest()[:32]
            if os.path.lexists(RECEIPTS / ("request-" + child + ".json")):
                raise RuntimeError("retry already recorded; reconcile instead of restaging")
            if os.path.lexists("/opt/arthexis/.activation-pending"):
                raise RuntimeError("pending activation blocks retry")
    if preserve_arthexis:
        import sys
        sys.path.insert(0, str(SOURCE))
        from gway_remote.abb_deployment_policy import resolve
        installed = json.loads(read_root_file(POLICY))
        if (installed.get("schema") != 1 or set(installed.get("applications", {})) != set(APPS)
                or installed["applications"]["arthexis"] != pins["arthexis"]):
            raise RuntimeError("Arthexis policy changed; refusing Reports-only update")
        if resolve("arthexis")["revision"] != pins["arthexis"]:
            raise RuntimeError("Arthexis recipe changed")
    for app, pin in pins.items():
        if (preserve_reports and app == "ocpp_reports") or (preserve_arthexis and app == "arthexis"):
            continue
        upstream = run("git", "ls-remote", "--exit-code",
                       "https://github.com/arthexis/" + APPS[app] + ".git", "refs/heads/main")
        if upstream.split() != [pin, "refs/heads/main"]:
            raise RuntimeError("reviewed application main has changed: " + app)
    inventory = json.loads(run("ansible-inventory", "-i", str(SOURCE / "ansible/inventory/deployment.yml"),
                               "--host", "ocpp-abb-1"))
    if (inventory.get("remote_managed_repositories") != []
            or sorted(inventory.get("abb_deployment_repositories", [])) != sorted(APPS.values())):
        raise RuntimeError("ABB canonical inventory does not grant exact scoped eligibility")
    if run("cat", "/opt/ocpp-reports/role") != "watchtower":
        raise RuntimeError("unexpected Reports role")
    for service in ("ocpp-csms", "ocpp-reports-collector", "ocpp-reports-ingest",
                    "ocpp-reports-dashboard", "ocpp-reports-dashboard-admin", "ocpp-reports-dashboard-audi"):
        run("systemctl", "is-active", "--quiet", service + ".service")
    files = SOURCE / "deploy" / "abb"
    template = read_root_file(files / "deploy.sh.in")
    assets = {} if preserve_arthexis else {name: read_root_file(files / name) for name in ("arthexis.yml", "arthexis-activate.py",
                 "arthexis-drive.yml", "arthexis-drive.socket", "arthexis-drive@.service")}
    desired = (json.dumps({"schema": 1, "applications": pins}, sort_keys=True) + "\n").encode()
    if retry_failed_request is not None:
        checkout = ROOT / "arthexis" / pins["arthexis"]
        require_dir(checkout)
        if read_root_file(checkout / "deploy.sh", 0o755) != rendered(template, "arthexis", pins["arthexis"]):
            raise RuntimeError("retry runner changed; separate review required")
        for name, content in assets.items():
            if name != "arthexis.yml" and read_root_file(checkout / name, 0o644) != content:
                raise RuntimeError("retry asset changed; separate review required")
        read_root_file(checkout / "arthexis.yml", 0o644)
    if not apply:
        return {"status": "planned", "applications": pins}
    require_dir(ROOT.parent)
    require_dir(POLICY.parent)
    mkdir(ROOT)
    owner = pwd.getpwnam("ubuntu")
    mkdir(RECEIPTS, 0o700, owner.pw_uid, owner.pw_gid)
    for app, pin in pins.items():
        if (preserve_reports and app == "ocpp_reports") or (preserve_arthexis and app == "arthexis"):
            continue
        parent = ROOT / APPS[app]
        mkdir(parent)
        checkout = parent / pin
        mkdir(checkout)
        atomic(checkout / "deploy.sh", rendered(template, app, pin), 0o755)
        if app == "arthexis":
            for name, content in assets.items():
                if retry_failed_request is not None and name == "arthexis.yml":
                    replace_failed_playbook(checkout, content, retry_failed_request)
                else:
                    atomic(checkout / name, content, 0o644)
    # Publish last, after both complete immutable recipes exist.
    atomic(POLICY, desired, 0o644, replace=True)
    return {"status": "staged", "applications": pins}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-gway-revision", required=True)
    parser.add_argument("--arthexis-revision", required=True)
    parser.add_argument("--reports-revision", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--preserve-reports", action="store_true")
    parser.add_argument("--preserve-arthexis", action="store_true")
    parser.add_argument("--retry-failed-request")
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname() != "ocpp-abb-1":
        parser.error("root on exact ABB node required")
    if not SHA.fullmatch(args.expected_gway_revision):
        parser.error("exact reviewed GWay revision required")
    for path in (SOURCE, *SOURCE.parents, SOURCE / "deploy", SOURCE / "deploy" / "abb"):
        require_dir(path)
    if run("git", "-C", str(SOURCE), "rev-parse", "HEAD") != args.expected_gway_revision:
        parser.error("wrong reviewed GWay checkout")
    if run("git", "-C", str(SOURCE), "status", "--porcelain", "--untracked-files=all"):
        parser.error("dirty GWay checkout")
    os.umask(0o022)
    pins = {"arthexis": args.arthexis_revision, "ocpp_reports": args.reports_revision}
    if not args.apply:
        print(json.dumps(stage(pins, apply=False, preserve_reports=args.preserve_reports, preserve_arthexis=args.preserve_arthexis, retry_failed_request=args.retry_failed_request), sort_keys=True))
        return
    lock = os.open(POLICY.parent / ".abb-deployment-stage.lock",
                   os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("unsafe stage lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(stage(pins, apply=True, preserve_reports=args.preserve_reports, preserve_arthexis=args.preserve_arthexis, retry_failed_request=args.retry_failed_request), sort_keys=True))
    finally:
        os.close(lock)


if __name__ == "__main__":
    main()
