"""Hosted-only authorization of a requested immutable, CI-reviewed main revision."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPO = "arthexis/gway-remote"
SHA = re.compile("[0-9a-f]{40}")


def require(ok):
    if not ok:
        raise ValueError("unverified deployment admission")


def read(path):
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{REPO}/{path}"], timeout=30)
    return json.loads(data)


def authorize(env, checkout, get=read):
    target, requested = env.get("TARGET_SHA", ""), env.get("REQUESTED_SHA", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "")
    mode = env.get("REQUESTED_MODE", "deploy")
    correlation = env.get("REQUESTED_CORRELATION", "")
    require(mode in ("deploy", "deploy-gway-001-only", "inspect", "finish-original"))
    require(bool(re.fullmatch("[0-9a-f]{64}", correlation)) if mode == "finish-original" else not correlation)
    require(env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_REPOSITORY") == REPO
            and env.get("GITHUB_ACTOR") == "arthexis"
            and env.get("GITHUB_TRIGGERING_ACTOR") == "arthexis"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and SHA.fullmatch(target) and target != "0"*40
            and target == requested == checkout
            and re.fullmatch("[1-9][0-9]*", attempt))
    branch = get("branches/main")
    require(branch["commit"]["sha"] == target)
    if mode == "deploy-gway-001-only":
        require(branch.get("protected") is True)
    associated = get(f"commits/{target}/pulls?per_page=100")
    require(type(associated) is list and len(associated) < 100)
    matches = [pr for pr in associated if pr.get("merge_commit_sha") == target
               and pr.get("merged_at") and pr.get("base", {}).get("ref") == "main"]
    require(len(matches) == 1)
    head = matches[0]["head"]["sha"]
    require(SHA.fullmatch(head))
    # PR CI proves the final source tree, never a merely associated older head.
    require(get(f"git/commits/{head}")["tree"]["sha"] ==
            get(f"git/commits/{target}")["tree"]["sha"])
    runs = get(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100")
    rows = runs["workflow_runs"]
    require(type(rows) is list and runs["total_count"] == len(rows) and rows)
    latest = max(rows, key=lambda item: (item["run_number"], item["run_attempt"]))
    require(latest["head_sha"] == head and latest["event"] == "pull_request"
            and latest["status"] == "completed" and latest["conclusion"] == "success")
    enabled = "true" if mode == "deploy" else "false"
    if mode == "deploy-gway-001-only":
        return {"sha": target, "attempt": attempt, "deploy": "true", "watchtower_deploy": "false"}
    return {"sha": target, "attempt": attempt, "deploy": enabled, "watchtower_deploy": enabled}


def main():
    try:
        checkout = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=15).strip()
        values = authorize(os.environ, checkout)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Manual deployment admission refused; check exact requested main revision and reviewed CI.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
