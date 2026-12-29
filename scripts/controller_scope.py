"""Bound mixed-version operation to a reviewed runtime pair under the operator lock."""
import hashlib
import json
import time
import os
from pathlib import Path
import re
import subprocess
import sys

# Comparison points only. Always install the exact admitted main revision.
GATEWAY = "8463712ebeb3b2ba366a5848fe2164755944c505"
BASE = "7e0ef9061aa9aca37d0c7a3177ee8d05d96fd8f3"
REVIEWED = "0d22c978100e36ef3deaf554f2912932a2fc16f1"
ORCHESTRATION = {
    "scripts/controller_scope.py", "scripts/authorize-backend-release.py",
    "scripts/deploy-backend-local.sh", "scripts/deploy-backend-verify.sh",
    "scripts/deploy-backend-pair.py", ".github/workflows/deploy-backend.yml",
}


def compatible(changed):
    return all(name in ORCHESTRATION or name.startswith(("docs/", "tests/"))
               for name in changed)


def witness(report):
    return (isinstance(report, dict)
            and report.get("schema") == "watchtower-recovery-inspection/v1"
            and report.get("pointer") == GATEWAY
            and report.get("active_runtime") == "verified"
            and report.get("journal") == "absent")


def fresh(stamp, now):
    return 0 <= now - int(stamp) <= 900


def check(stage, target, controller):
    if stage not in ("before", "after") or not re.fullmatch("[0-9a-f]{40}", target):
        raise ValueError("invalid scope")
    git = ["git", "--no-replace-objects"]
    subprocess.run(git + ["merge-base", "--is-ancestor", REVIEWED, target], check=True)
    delta = subprocess.check_output(git + [
        "diff", "--no-renames", "--name-only", "-z", REVIEWED, target, "--"])
    if not compatible(os.fsdecode(delta).split("\0")[:-1]):
        raise ValueError("unreviewed mixed-version change")
    expected = BASE if stage == "before" else target
    digest = hashlib.sha256(controller.EXECUTABLE.read_bytes()).hexdigest()
    if controller.controller_evidence(running_digest=digest)["installed_sha"] != expected:
        raise ValueError("controller receipt mismatch")
    if stage == "after" and not controller.verified_noop(Path.cwd(), target):
        raise ValueError("controller package mismatch")
    env = dict(os.environ, GITHUB_SHA=expected, PUSH_BEFORE=expected)
    subprocess.run(["bash", "scripts/deploy-backend-base.sh", "local"], env=env, check=True)
    subprocess.run(["bash", "scripts/deploy-backend-verify.sh", "--preserve-watchtower", GATEWAY],
                   env=env, check=True)
    print(f"Scope gway-001 {stage} controller={expected} preserved_gateway={GATEWAY}")


if __name__ == "__main__":
    if sys.argv[1:] == ["witness"]:
        raise SystemExit(0 if witness(json.load(sys.stdin)) else 1)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gway_remote import controller_release
    from gway_remote.deployment import health, local_api_token

    health(local_api_token())
    check(sys.argv[1], os.environ["GITHUB_SHA"], controller_release)
    if sys.argv[1] == "before" and not fresh(os.environ["INSPECTED_AT"], time.time()):
        raise SystemExit("inspection expired during queue or preflight")
