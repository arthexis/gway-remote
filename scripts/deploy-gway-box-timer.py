"""Owner-only fixed inactive runtime deployment, not backup or configuration."""
import argparse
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
from urllib.request import Request, urlopen


REPO = "arthexis/gway-box"
ORIGIN = "https://github.com/arthexis/gway-box.git"
WORKFLOW = ".github/workflows/offline-contract.yml"
JOBS = frozenset({"unit", "offline-integrity", "postgres-offline", "native-resolver-offline",
                  "ansible-offline", "arm64-offline", "real-components-arm64-offline",
                  "remaining-public-arm64-offline", "owner-components-arm64-offline",
                  "bastion-arm64-offline", "owner-boundary-offline", "codex-native-offline"})
FILES = ("scripts/gway-box.py", "scripts/recovery-timer.py", "scripts/recovery-schedule.py",
         "scripts/recovery-policy.py", "docs/recovery/policy-v1.schema.json")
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
    if len(parent_shas) != 2 or parent_shas[1] != head or tree != head_tree or not SHA.fullmatch(tree):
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
        raise ValueError("all twelve offline jobs must succeed")
    return {"tree": tree, "head": head, "run_id": run["id"]}


def require_operator_lock(owner):
    # Inherit and validate the existing GWay Remote deploy/prune lock. The
    # operator owns both routes; no new authority or lock is created.
    path = Path(owner.pw_dir) / ".local/state/gway-remote/deploy.lock"
    named = path.lstat()
    held = os.fstat(9)
    if (path.resolve(strict=True) != path or not stat.S_ISREG(held.st_mode)
            or held.st_uid != owner.pw_uid or held.st_mode & 0o077 or held.st_nlink != 1
            or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)):
        raise PermissionError("existing operator deployment lock required")
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)


def check_installed(checkout):
    for relative in FILES:
        target = Path("/opt/gway-box") / relative
        info = target.lstat()
        if (target.resolve(strict=True) != target or not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0 or info.st_gid != 0 or info.st_mode & 0o777 != 0o644
                or hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256((checkout / relative).read_bytes()).digest()):
            raise ValueError("installed timer runtime did not match reviewed source")


def install(revision, number):
    uid = os.geteuid()
    owner = pwd.getpwuid(uid)
    if uid == 0 or owner.pw_name != "arthe" or socket.gethostname().split(".")[0] != "gway-001":
        raise PermissionError("existing gway-001 installation owner required")
    require_operator_lock(owner)
    if (os.environ.get("GITHUB_REPOSITORY") != "arthexis/gway-remote"
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_ACTOR") != "arthexis"
            or os.environ.get("GITHUB_SHA") != api("repos/arthexis/gway-remote/branches/main")["commit"]["sha"]):
        raise PermissionError("current owner-dispatched GWay Remote main required")
    evidence = verify_release(revision, number)
    env = os.environ.copy()
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GIT_TRACE", "GIT_CURL_VERBOSE", "PYTHONPATH"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", HOME=owner.pw_dir)
    def git(checkout, *args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], env=env,
                                       text=True, timeout=60).strip()
    with tempfile.TemporaryDirectory(prefix="gway-box-reviewed-") as temp:
        checkout = Path(temp) / "box"
        subprocess.run(["git", "clone", "--depth", "1", "--branch", "main", ORIGIN, str(checkout)],
                       env=env, check=True, timeout=120)
        if (git(checkout, "rev-parse", "HEAD") != revision
                or git(checkout, "rev-parse", "HEAD^{tree}") != evidence["tree"]
                or git(checkout, "status", "--porcelain", "--untracked-files=all")
                or git(checkout, "remote", "get-url", "origin") != ORIGIN):
            raise ValueError("checkout not the exact reviewed merge tree")
        if verify_release(revision, number) != evidence:
            raise ValueError("release evidence changed before installation")
        # Existing installation owner uses existing Ansible escalation only;
        # never grant sudo, run an arbitrary command, install a policy or arm
        # either the new or old backup timer.
        subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/ansible-playbook", "-i", "localhost,",
                        str(checkout / "packaging/ansible/install-timer-runtime.yml"),
                        "--extra-vars", '{"box_timer_install":true}'], cwd=checkout,
                       env=env, check=True, timeout=300)
        check_installed(checkout)
    print(f"BOX_TIMER_RUNTIME_INSTALLED revision={revision} ci_run={evidence['run_id']} activation=false")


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
