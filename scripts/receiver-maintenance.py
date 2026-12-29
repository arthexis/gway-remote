#!/usr/bin/python3 -IB
"""One-shot receiver maintenance through the enrolled executor account."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
ROOT = Path("/opt/gway-remote")
STATE = ROOT / ".receiver-maintenance"
SCRIPT = SOURCE / "scripts/receiver-maintenance.py"
INSTALLER = SOURCE / "scripts/install-package-archive.py"
POLICY = Path("/etc/gway-remote/executor-identity.json")
ID = re.compile("[0-9a-f]{32}")
DIGEST = re.compile("[0-9a-f]{64}")


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def durable(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(data, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def state_path(request):
    require(ID.fullmatch(request), "invalid request")
    return STATE / (request + ".json")


def unit(request):
    return "gway-receiver-maintenance-" + request + ".service"


def origin(request):
    paths = [line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
             if line.startswith("0::")]
    require(len(paths) == 1 and Path(paths[0]).name == "gway-exec-" + request + ".service"
            and paths[0].startswith("/user.slice/") and ".." not in Path(paths[0]).parts,
            "request must own the originating executor unit")
    return paths[0]


def trusted_source(record):
    for directory in (SOURCE, *SOURCE.parents, SOURCE / "scripts", SOURCE / "gway_remote"):
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "protected source directory required")

    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(SOURCE), *args],
                                       timeout=15, stderr=subprocess.DEVNULL).strip()

    require(git("rev-parse", "--verify", "HEAD").decode() == record["revision"]
            and git("config", "--get-all", "remote.origin.url")
            == b"https://github.com/arthexis/gway-remote.git"
            and not git("status", "--porcelain", "--untracked-files=all"),
            "reviewed clean source required")
    for item in (SCRIPT, INSTALLER, *list((SOURCE / "gway_remote").rglob("*.py"))):
        info = item.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "untrusted source file")


def account(api):
    return api["required_selected_user"](POLICY)


LEDGER_QUERY = """
import sqlite3, sys
with sqlite3.connect('file:' + sys.argv[1] + '?mode=ro', uri=True, timeout=2) as db:
    row = db.execute('SELECT node,status,exit_code,finished_at,truncated FROM jobs WHERE id=?',
                     (sys.argv[2],)).fetchone()
    gate = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_admission_gate'").fetchone()
    frozen = gate and db.execute("SELECT 1 FROM job_admission_gate LIMIT 1").fetchone()
if frozen:
    print('frozen')
elif not row or row[0] != sys.argv[3]:
    print('missing')
elif row[1] == 'succeeded' and row[2] == 0 and row[3] and row[4] == 0:
    print('returned')
else:
    print('waiting' if row[1] in ('queued', 'running') else
          'failed' if row[1] in ('failed', 'timed_out', 'cancelled') and row[3] else 'unknown')
"""


def job_status(record):
    # Query the ledger as the installation account.
    from gway_remote.node_exec_identity import state_dir
    user = record["account"]
    return subprocess.check_output(
        ["/usr/bin/sudo", "-n", "-H", "-u", user, "/usr/bin/python3", "-IB", "-c", LEDGER_QUERY,
         str(state_dir(user) / "jobs.sqlite3"), record["request"], record["node"]],
        text=True, timeout=6, cwd="/", stderr=subprocess.DEVNULL).strip()


def retired(record):
    path = Path("/sys/fs/cgroup") / record["origin"].lstrip("/")
    try:
        path.stat()
    except FileNotFoundError:
        return True
    return False


def wait_for_return(record):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = job_status(record)
        require(result in ("waiting", "returned"), "origin unconfirmed")
        if result == "returned" and retired(record):
            return
        time.sleep(1)
    raise RuntimeError("origin still active")


def check_transaction(record, api, gate):
    require(record["node"] == os.uname().nodename and
            account(api) == gate.user == record["account"], "identity drift")
    identity = ROOT / ".executor-identity-transition.json"
    if os.path.lexists(identity):
        info = identity.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077
                and info.st_size <= 4096 and json.loads(identity.read_bytes()).get("phase")
                in ("complete", "rolled_back"), "identity transition requires review")
    require(not os.path.lexists(gate.journal), "package recovery required")
    require(not os.path.lexists(ROOT / ".gway_remote.next"), "pending package pointer")


def activate(record, api):
    gate = api["ExecutorGate"](ROOT)
    with api["package_installation_lock"](ROOT):
        check_transaction(record, api, gate)
        require(os.readlink(ROOT / "gway_remote") ==
                ".package-releases/" + record["previous"] + "/gway_remote", "pointer drift")
        artifacts = api["artifacts"]
        sha, archive = artifacts.committed_archive(SOURCE)
        require(sha == record["revision"] and artifacts.sha256(archive) == record["target"],
                "archive drift")
        return api["install"](SOURCE, ROOT, gate=gate, maintenance_transition=True,
                              expected_artifact=(record["revision"], record["target"]))


def submit(record):
    path = state_path(record["request"])
    with open(STATE / ".lock", "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            previous = json.loads(path.read_bytes())
            require(all(previous.get(k) == v for k, v in record.items()), "request drift")
            return previous
        for other in STATE.glob("*.json"):
            require(json.loads(other.read_bytes())["state"] in ("verified", "reconciled"),
                    "prior maintenance requires inspection")
        pending = dict(record, state="accepted")
        durable(path, pending)
        # An ambiguous launch keeps the original receipt. Never start it again.
        subprocess.run(["/usr/bin/systemd-run", "--system", "--quiet", "--collect",
                        "--no-block", "--unit=" + unit(record["request"]),
                        "--property=Type=exec", "--property=Restart=no",
                        "--property=RuntimeMaxSec=1500", "--property=UMask=0077",
                        "/usr/bin/python3", "-IB", str(SCRIPT), "worker", record["request"]],
                       check=True, timeout=10, cwd="/")
        return pending


def work(request):
    path = state_path(request)
    with open(STATE / (request + ".lock"), "a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = json.loads(path.read_bytes())
        require(record["state"] == "accepted" and record["request"] == request,
                "already consumed")
        record["state"] = "waiting"
        durable(path, record)
        try:
            trusted_source(record)
            api = runpy.run_path(str(INSTALLER))
            wait_for_return(record)
            record["state"] = "transition"
            durable(path, record)
            result = activate(record, api)
            require(result["sha256"] == record["target"], "postcondition mismatch")
            record.update(state="verified", sha256=result["sha256"], changed=result["changed"])
        except Exception as exc:
            record.update(state="inspection_required", failure=type(exc).__name__)
            durable(path, record)
            raise
        durable(path, record)


def status(request):
    result = json.loads(state_path(request).read_bytes())
    require(result["request"] == request, "receipt identity mismatch")
    result["unit"] = unit(request)
    result["unit_load_state"] = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--property=LoadState", "--value", unit(request)],
        text=True, timeout=5).strip()
    return result


def reconcile(request):
    """Preserve an uncertain result and record the independently observed release."""
    path = state_path(request)
    with open(STATE / ".lock", "a+b") as admission, open(STATE / (request + ".lock"), "a+b") as worker:
        for lock in (admission, worker):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        observed = status(request)
        record = json.loads(path.read_bytes())
        if record["state"] in ("verified", "reconciled"):
            return record
        require(record["state"] in ("accepted", "waiting", "transition", "inspection_required")
                and observed["unit_load_state"] == "not-found" and retired(record),
                "maintenance may still be active")
        trusted_source(record)
        api = runpy.run_path(str(INSTALLER))
        gate = api["ExecutorGate"](ROOT)
        with api["package_installation_lock"](ROOT):
            check_transaction(record, api, gate)
            require(job_status(record) in ("returned", "failed"), "ledger recovery required")
            active = ROOT / "gway_remote"
            pointer = os.readlink(active)
            choices = {".package-releases/" + record[k] + "/gway_remote": record[k]
                       for k in ("previous", "target")}
            require(pointer in choices, "unrelated release")
            gate.verify(active)
            record.update(prior_state=record["state"], state="reconciled",
                          observed_sha256=choices[pointer], outcome="unconfirmed")
            durable(path, record)
            return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("submit", "worker", "status", "reconcile"))
    parser.add_argument("request")
    parser.add_argument("binding", nargs="*")
    args = parser.parse_args()
    require(os.geteuid() == 0, "existing administrative authority required")
    path = state_path(args.request)
    if args.action == "submit":
        require(len(args.binding) == 4, "node revision target previous required")
        node, revision, target, previous = args.binding
        require(node == os.uname().nodename and re.fullmatch("gway-[0-9]{3}", node)
                and re.fullmatch("[0-9a-f]{40}", revision)
                and DIGEST.fullmatch(target) and DIGEST.fullmatch(previous)
                and previous != target, "invalid target")
        record = dict(node=node, revision=revision, target=target, previous=previous,
                      request=args.request, origin=origin(args.request))
        trusted_source(record)
        api = runpy.run_path(str(INSTALLER))
        record["account"] = account(api)
        require(os.environ.get("SUDO_UID") == str(pwd.getpwnam(record["account"]).pw_uid),
                "installation account required")
        STATE.mkdir(mode=0o700, exist_ok=True)
    info = STATE.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077,
            "unsafe maintenance state")
    if args.action == "submit":
        result = submit(record)
    elif args.action == "reconcile":
        require(not args.binding, "reconcile accepts a request ID only")
        result = reconcile(args.request)
    elif args.action == "worker":
        require(not args.binding and any(
            line == "0::/system.slice/" + unit(args.request)
            for line in Path("/proc/self/cgroup").read_text().splitlines()),
            "independent transient unit required")
        work(args.request)
        return
    else:
        require(not args.binding, "status accepts a request ID only")
        result = status(args.request)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
