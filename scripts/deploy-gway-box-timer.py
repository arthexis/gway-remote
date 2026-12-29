"""Owner-only inactive runtime and private draft installation on 001."""
import argparse
from contextlib import contextmanager
import ast
import fcntl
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
import time
from urllib.request import Request, urlopen


REPO = "arthexis/gway-box"
SQLITE_PACKAGE_FILE = "gway-box-sqlite-3-55-0_3.55.0-1_arm64.deb"
SQLITE_PACKAGE_URL = "https://github.com/arthexis/gway-box/releases/download/box-sqlite-3.55.0-1/" + SQLITE_PACKAGE_FILE
SQLITE_PACKAGE_SHA256 = "251ff046e9758aa6c2648ba14c523bf4ead0a561b673306ac5343d32dc55c84e"
SQLITE_SOURCE_ID = "2026-12-07 14:18:39 c63252be05c68d554991a6c822b67595ea358916c16f2c27d1c611000e56a985"
ORIGIN = "https://github.com/arthexis/gway-box.git"
WORKFLOW = ".github/workflows/offline-contract.yml"
JOBS = frozenset({"unit", "offline-integrity", "postgres-offline", "native-resolver-offline",
                  "ansible-offline", "arm64-offline", "real-components-arm64-offline",
                  "remaining-public-arm64-offline", "owner-components-arm64-offline",
                  "bastion-arm64-offline", "owner-boundary-offline", "codex-native-offline",
                  "box-operator-policy"})
# Fixed independently reviewed source closure from Box's recovery package.
# A future closure change requires a reviewed update here; never trust a
# configuration-supplied path or expand deployment scope dynamically.
RECOVERY_PLAYBOOK = "packaging/ansible/install-owner-review-001.yml"
STATIC_UNIT = "packaging/systemd/gway-box-owner-once.service"
STATIC_UNIT_SHA = "a788c15dbc49e26751589e52791906eaf328635e67fa7902793ff1c131712c51"
PROPOSAL_INPUTS = (STATIC_UNIT, "packaging/ansible/install-recovery-runtime.yml",
                   "scripts/compose-recovery-dispatch.py", "scripts/compose-recovery-selection.py",
                   "docs/recovery/gway-001.resources.json", "docs/recovery/gway-001.selection.json",
                   "docs/recovery/gway-001.dependencies.json")
RUNTIME_FILES = (
    "scripts/gway-box.py",
    "scripts/recovery-timer.py",
    "scripts/recovery-opportunity.py",
    "scripts/recovery-schedule.py",
    "scripts/recovery-policy.py",
    "scripts/recovery-owner-reservation.py",
    "scripts/shared-maintenance-lock.py",
    "scripts/recovery-system-admission.py",
    "scripts/recovery-systemd.py",
    "scripts/recovery-quiescence.py",
    "scripts/recovery-selected-stage.py",
    "scripts/recovery-supervisor.py",
    "scripts/recovery-selection.py",
    "scripts/recovery-inventory.py",
    "scripts/verify-recovery-contract.py",
    "scripts/verify-offline-bundle.py",
    "scripts/build-offline-bundle.py",
    "scripts/capture-stable-resource.py",
    "scripts/restore-worktree.py",
    "scripts/snapshot-sqlite.py",
    "scripts/restore-sqlite.py",
    "scripts/snapshot-postgresql.py",
    "scripts/recovery-media.py",
    "scripts/recovery-card-writer.py",
    "scripts/recovery-journal.py",
    "scripts/recovery-owner-bridge.py",
    "scripts/recovery-assembly.py",
    "scripts/recovery-coordinator.py",
    "scripts/recovery-installed.py",
    "scripts/recovery-notices.py",
    "scripts/recovery-audit.py",
    "scripts/recovery-generation.py",
    "scripts/recovery-base.py",
    "docs/recovery/policy-v1.schema.json",
)
PROFILE_FILES = ("scripts/recovery-fleet.py", "scripts/recovery_discovery.py",
                 "scripts/recovery_providers.py")
ADAPTER = "owners/components/group-adapters.py"
ADAPTER_SHA = "4843ddbfc0af0a69bbed0fa8c71eb32542aa3b4d8e7c391f3711a41890e42d29"
ARCHIVE = {
    "owners/components/root.py": "c6e710e1340c6a31f1bfc84bfac98327bec0f8fc66b2098474a32d7be947853c",
    "owners/components/media.py": "2c9d5d890b48d0aa413047981d4cb17b91b78c5a743bfb565b1ec71b0b1c5a98"
}
FILES = RUNTIME_FILES + PROFILE_FILES + (ADAPTER, *ARCHIVE)


def installed_relative(name):
    if name not in FILES:
        raise ValueError("outside reviewed recovery closure")
    if name in ARCHIVE:
        return f"scripts/archive-{Path(name).stem}-{ARCHIVE[name]}.py"
    return f"scripts/group-adapters-{ADAPTER_SHA}.py" if name == ADAPTER else name


SHA = re.compile(r"[0-9a-f]{40}\Z")


def inputs(revision, pull_request):
    if not isinstance(revision, str) or not SHA.fullmatch(revision) or revision == "0" * 40:
        raise ValueError("full immutable merge SHA required")
    if not isinstance(pull_request, str) or not re.fullmatch(r"[1-9][0-9]{0,8}", pull_request):
        raise ValueError("positive PR number required")
    return revision, int(pull_request)


def api(endpoint):
    # Public repository evidence only; no credentials, alternate origins or
    # arbitrary URLs. Bound both network time and response size.
    request = Request("https://api.github.com/" + endpoint,
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "gway-box-deploy"})
    with urlopen(request, timeout=15) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("oversized GitHub response")
    return json.loads(raw)


def verify_release(revision, number, *, read=api):
    """Require the current main tree to be the exact successful PR head tree."""
    base = f"repos/{REPO}"
    main = read(f"{base}/branches/main")["commit"]
    pr = read(f"{base}/pulls/{number}")
    if (main["sha"] != revision or pr.get("merged") is not True or pr.get("draft") is not False
            or pr.get("merge_commit_sha") != revision or pr["number"] != number
            or pr["base"]["ref"] != "main" or pr["base"]["repo"]["full_name"] != REPO
            or pr["head"]["repo"]["full_name"] != REPO):
        raise ValueError("current merged same-repository main PR required")
    head = pr["head"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("invalid tested head")
    parent_shas = [item["sha"] for item in main["parents"]]
    head_tree = read(f"{base}/git/commits/{head}")["tree"]["sha"]
    tree = main["commit"]["tree"]["sha"]
    # GitHub associates both merge and squash commits with the merged PR.
    # Require the exact tested tree in either case; a merge commit must also
    # retain the tested head as its second parent.
    merge_parent_ok = (len(parent_shas) == 2 and parent_shas[1] == head)
    squash_parent_ok = (len(parent_shas) == 1 and parent_shas[0] not in (head, revision))
    if (not (merge_parent_ok or squash_parent_ok)
            or any(not isinstance(parent, str) or not SHA.fullmatch(parent) for parent in parent_shas)
            or tree != head_tree or not SHA.fullmatch(tree)):
        raise ValueError("merge tree differs from tested PR head")
    response = read(f"{base}/actions/workflows/offline-contract.yml/runs?head_sha={head}&event=pull_request&per_page=100")
    rows = response["workflow_runs"]
    if response["total_count"] != len(rows) or not 0 < len(rows) <= 100:
        raise ValueError("incomplete exact-head workflow evidence")
    eligible = [r for r in rows if r.get("head_sha") == head and r.get("event") == "pull_request"
                and r.get("path", "").split("@")[0] == WORKFLOW
                and r.get("head_repository", {}).get("full_name") == REPO]
    if not eligible:
        raise ValueError("exact-head offline CI unavailable")
    run = max(eligible, key=lambda r: (r["run_number"], r["run_attempt"]))
    if (run["status"] != "completed" or run["conclusion"] != "success"
            or type(run["id"]) is not int or run["id"] <= 0
            or type(run["run_attempt"]) is not int or run["run_attempt"] <= 0):
        raise ValueError("latest exact-head CI not successful")
    jobs = read(f"{base}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    rows = jobs["jobs"]
    if (jobs["total_count"] != len(JOBS) or len(rows) != len(JOBS)
            or {row["name"] for row in rows} != JOBS
            or any(row["status"] != "completed" or row["conclusion"] != "success" for row in rows)):
        raise ValueError("all thirteen offline jobs must succeed")
    return {"tree": tree, "head": head, "run_id": run["id"]}


@contextmanager
def runtime_publication(owner):
    """Only writers of the inactive Box runtime contend here."""
    directory = Path(owner.pw_dir) / ".local/state/gway-box"
    if directory.resolve() != directory:
        raise PermissionError("noncanonical Box state")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner.pw_uid
            or info.st_mode & 0o022 or directory.resolve(strict=True) != directory):
        raise PermissionError("unsafe Box state")
    path = directory / "runtime-publication.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        held = os.fstat(fd)
        if (not stat.S_ISREG(held.st_mode) or held.st_uid != owner.pw_uid
                or held.st_mode & 0o077 or held.st_nlink != 1):
            raise PermissionError("unsafe Box runtime lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(held, path.lstat()):
            raise PermissionError("Box runtime lock changed")
        yield
    finally:
        os.close(fd)


def check_reviewed_closure(checkout):
    """Read the exact reviewed Box checker without executing it."""
    checker = checkout / "scripts/check-timer-install-target.py"
    raw = checker.read_bytes()
    if len(raw) > 256 * 1024:
        raise ValueError("oversized recovery closure declaration")
    if file_digest(checkout / STATIC_UNIT) != STATIC_UNIT_SHA:
        raise ValueError("unreviewed owner unit")
    if file_digest(checkout / ADAPTER) != ADAPTER_SHA:
        raise ValueError("owner adapter differs from reviewed release")
    if any(file_digest(checkout / name) != pin for name, pin in ARCHIVE.items()):
        raise ValueError("archive module differs from reviewed release")
    tree = ast.parse(raw, filename=str(checker))
    for name, expected in (("RECOVERY_RUNTIME_FILES", RUNTIME_FILES),
                           ("FLEET_FILES", PROFILE_FILES)):
        writes = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
                  and node.id == name and isinstance(node.ctx, ast.Store)]
        assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                       and node.targets == writes]
        if (len(writes) != 1 or len(assignments) != 1
                or ast.literal_eval(assignments[0].value) != expected):
            raise ValueError("Box recovery source closure differs from reviewed scope")
    for relative in (*FILES, RECOVERY_PLAYBOOK, *PROPOSAL_INPUTS, "scripts/check-timer-install-target.py",
                     "packaging/ansible/tasks/require-inactive-timer.yml"):
        source = checkout / relative
        info = source.lstat()
        if source.resolve(strict=True) != source or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("reviewed recovery source is not a regular file")


def file_digest(path, *, installed=False, uid=0, gid=0):
    """Hash a canonical fixed regular file and recheck identity/metadata."""
    if path.resolve(strict=True) != path:
        raise ValueError("recovery source or installed path is not canonical")
    before = path.lstat()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        def stamp(row):
            return (row.st_dev, row.st_ino, row.st_mode, row.st_uid, row.st_gid,
                    row.st_nlink, row.st_size, row.st_mtime_ns, row.st_ctime_ns)
        if (stamp(info) != stamp(before) or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or not 0 < info.st_size <= 4 * 1024 * 1024
                or (installed and (info.st_uid != uid or info.st_gid != gid
                                   or stat.S_IMODE(info.st_mode) != 0o644))):
            raise ValueError("unsafe recovery runtime file")
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        if (len(data) != info.st_size or stamp(os.fstat(fd)) != stamp(info)
                or stamp(path.lstat()) != stamp(info) or path.resolve(strict=True) != path):
            raise ValueError("recovery runtime changed during verification")
        return hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def check_installed(checkout, *, target_root=Path("/opt/gway-box"), uid=0, gid=0):
    manifest = {}
    for relative in FILES:
        source = file_digest(checkout / relative)
        target = file_digest(target_root / installed_relative(relative), installed=True, uid=uid, gid=gid)
        if source != target or source != ARCHIVE.get(relative, source) or (relative == ADAPTER and source != ADAPTER_SHA):
            raise ValueError("installed recovery runtime did not match reviewed source")
        manifest[relative] = source
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"verified_files": len(manifest), "manifest_sha256": hashlib.sha256(raw).hexdigest()}


RECEIVERS = {"gway-001": ("3a7c897e2af5dfc0249f50c3e4cb16f4ab59aef4", 209)}
RECEIVER_FILES = ("box-owner.py", "deploy-gway-box-timer.py")
RECEIVER_PLAY = "install-box-receiver.yml"


def receiver_plan(node, release, revision, source, *, root=Path("/opt"), uid=0, gid=0):
    """Immutable per-release files. Never adopt or repair untrusted paths."""
    if (node not in RECEIVERS or release != RECEIVERS[node]
            or not re.fullmatch("[0-9a-f]{40}", revision)):
        raise PermissionError("receiver outside reviewed node or release")
    base = root / "gway-box-owner"
    dest = base / revision
    for folder in (root, base, dest):
        if folder != root and not os.path.lexists(folder):
            continue
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_gid != gid
                or info.st_mode & 0o022 or folder.resolve(strict=True) != folder):
            raise PermissionError("unsafe receiver directory")
    if os.path.lexists(base / "disabled"):
        raise PermissionError("receiver revoked by owner")
    if dest.exists() and set(p.name for p in dest.iterdir()) - set(RECEIVER_FILES):
        raise PermissionError("unexpected receiver content")
    expected = {}
    for name in RECEIVER_FILES:
        expected[name] = file_digest(source / name)
        path = dest / name
        if os.path.lexists(path) and file_digest(path, installed=True, uid=uid, gid=gid) != expected[name]:
            raise ValueError("conflicting receiver")
    return dest, expected


def stage_sqlite_package(bundle):
    """Fetch the specific reviewed release package; never execute network bytes here."""
    request = Request(SQLITE_PACKAGE_URL, headers={"Accept": "application/octet-stream"})
    with urlopen(request, timeout=60) as response:
        package = response.read(4 * 1024 * 1024 + 1)
    if len(package) > 4 * 1024 * 1024 or hashlib.sha256(package).hexdigest() != SQLITE_PACKAGE_SHA256:
        raise ValueError("reviewed Box SQLite package digest differs")
    target = bundle / SQLITE_PACKAGE_FILE
    with target.open("xb") as stream:
        stream.write(package)


def reviewed_receiver(revision, number, remote, bundle):
    source = Path(__file__).resolve().parent
    dest, expected = receiver_plan(socket.gethostname(), (revision, number), remote, source)
    if os.environ.get("GITHUB_TRIGGERING_ACTOR") != "arthexis":
        raise PermissionError("owner trigger required")
    # Compare every additional input to the exact public main tree, including
    # the installer itself. No workflow input can choose a play or path.
    bundle.mkdir(mode=0o700)
    tree = api(f"repos/arthexis/gway-remote/contents/scripts?ref={remote}")
    reviewed = {row["name"]: row["sha"] for row in tree if row["type"] == "file"}
    for name in (*RECEIVER_FILES, RECEIVER_PLAY, "retire-box-proposal.py"):
        file_digest(source / name)
        data = (source / name).read_bytes()
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != reviewed[name]:
            raise ValueError("receiver source drift")
        # Keep Ansible plugin lookup away from the runner checkout.
        (bundle / name).write_bytes(data)
    stage_sqlite_package(bundle)
    return bundle / RECEIVER_PLAY, dest, expected


def install(revision, number):
    started = time.monotonic()
    phases = {}
    uid = os.geteuid()
    owner = pwd.getpwuid(uid)
    if uid == 0 or owner.pw_name != "arthe" or socket.gethostname().split(".")[0] != "gway-001":
        raise PermissionError("existing gway-001 installation owner required")
    if (os.environ.get("GITHUB_REPOSITORY") != "arthexis/gway-remote"
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_ACTOR") != "arthexis"
            or os.environ.get("GITHUB_SHA") != api("repos/arthexis/gway-remote/branches/main")["commit"]["sha"]):
        raise PermissionError("current owner-dispatched GWay Remote main required")
    evidence = verify_release(revision, number)
    phases["initial_admission_seconds"] = round(time.monotonic() - started, 3)
    env = os.environ.copy()
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GIT_TRACE", "GIT_CURL_VERBOSE", "PYTHONPATH"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", HOME=owner.pw_dir)
    def git(checkout, *args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], env=env,
                                       text=True, timeout=60).strip()
    with tempfile.TemporaryDirectory(prefix="gway-box-reviewed-") as temp:
        checkout = Path(temp) / "box"
        phase = time.monotonic()
        subprocess.run(["git", "clone", "--depth", "1", "--branch", "main", ORIGIN, str(checkout)],
                       env=env, check=True, timeout=120)
        if (git(checkout, "rev-parse", "HEAD") != revision
                or git(checkout, "rev-parse", "HEAD^{tree}") != evidence["tree"]
                or git(checkout, "status", "--porcelain", "--untracked-files=all")
                or git(checkout, "remote", "get-url", "origin") != ORIGIN):
            raise ValueError("checkout not the exact reviewed merge tree")
        check_reviewed_closure(checkout)
        phases["checkout_and_closure_seconds"] = round(time.monotonic() - phase, 3)
        phase = time.monotonic()
        with runtime_publication(owner):
            if verify_release(revision, number) != evidence:
                raise ValueError("release evidence changed before installation")
            remote = os.environ["GITHUB_SHA"]
            play, dest, expected = reviewed_receiver(revision, number, remote, Path(temp) / 'receiver')
            # Recheck the entire pinned play and local imports immediately before use.
            if git(checkout, "status", "--porcelain", "--untracked-files=all", "--ignored"):
                raise ValueError("unexpected owner play inputs")
            check_reviewed_closure(checkout)
            phases["final_admission_seconds"] = round(time.monotonic() - phase, 3)
            # Existing installation owner uses existing Ansible escalation only;
            # never grant sudo, run an arbitrary command, install a policy or arm
            # either the new or old backup timer.
            phase = time.monotonic()
            subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/ansible-playbook", "-i", "localhost,",
                            str(checkout / RECOVERY_PLAYBOOK), str(play),
                            "--extra-vars", json.dumps(dict(box_timer_install=True, box_profile_tools=True,
                                                         box_001_owner_adapter=True,
                                                       box_receiver_revision=remote,
                                                       box_sqlite_package_sha256=SQLITE_PACKAGE_SHA256,
                                                       box_sqlite_source_id=SQLITE_SOURCE_ID))], cwd=checkout,
                           env=env, check=True, timeout=300)
            phases["ansible_seconds"] = round(time.monotonic() - phase, 3)
            phase = time.monotonic()
            receipt = check_installed(checkout)
            if (receiver_plan(socket.gethostname(), (revision, number), remote, play.parent)
                    != (dest, expected) or any(file_digest(dest / name, installed=True) != digest
                                            for name, digest in expected.items())):
                raise ValueError("receiver verification failed")
            receipt.update(receiver_revision=remote, receiver_files=len(expected))
            phases["verification_seconds"] = round(time.monotonic() - phase, 3)
    phases["total_seconds"] = round(time.monotonic() - started, 3)
    result = {"revision": revision, "ci_run": evidence["run_id"], "activation": False,
              "tested_head": evidence["head"], "tree": evidence["tree"],
              "scope": "inactive-recovery-runtime-and-private-proposal", **receipt, "timings": phases}
    print("BOX_RECOVERY_RUNTIME_INSTALLED " + json.dumps(result, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verify-only", action="store_true")
    mode.add_argument("--install", action="store_true")
    args = parser.parse_args()
    revision, number = inputs(os.environ["BOX_TARGET_SHA"], os.environ["BOX_PULL_REQUEST"])
    if args.install:
        install(revision, number)
    else:
        print(json.dumps(verify_release(revision, number), sort_keys=True))


if __name__ == "__main__":
    main()
