"""Hosted-only authorization of a requested immutable, CI-reviewed main revision."""
from datetime import datetime
import time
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


def inspection(run_id, target, get, now):
    require(re.fullmatch("[1-9][0-9]{0,18}", run_id))
    path = f"actions/runs/{run_id}"
    run = get(path)
    require(run["id"] == int(run_id) and run["repository"]["full_name"] == REPO
            and run["path"] == ".github/workflows/deploy-backend.yml"
            and run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["head_sha"] == target and run["run_attempt"] == 1
            and run["actor"]["login"] == run["triggering_actor"]["login"] == "arthexis"
            and run["status"] == "completed" and run["conclusion"] == "success")
    page = get(path + "/attempts/1/jobs?per_page=100")
    require(page["total_count"] == len(page["jobs"]) < 100)
    jobs = [j for j in page["jobs"] if j["name"] == "inspect-watchtower"]
    require(len(jobs) == 1)
    job = jobs[0]
    require(job["run_id"] == run["id"] and job["head_sha"] == target
            and job["conclusion"] == "success" and "watchtower" in job["labels"])
    for name in ("Inspect recovery without starting services", "Verified controller pair witness"):
        require([s["conclusion"] for s in job["steps"] if s["name"] == name] == ["success"])
    stamp = int(datetime.strptime(job["started_at"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
    require(0 <= now - stamp <= 900)
    return str(stamp)


def authorize(env, checkout, get=read):
    target, requested = env.get("TARGET_SHA", ""), env.get("REQUESTED_SHA", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "")
    mode = env.get("REQUESTED_MODE", "deploy")
    evidence = env.get("INSPECTION_RUN", "")
    if mode != "deploy-gway-001-only":
        require(not evidence)
    correlation = env.get("REQUESTED_CORRELATION", "")
    require(mode in ("deploy", "deploy-gway-001-only", "inspect", "finish-original", "migrate-enrollment", "inspect-enrollment"))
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
    if mode in ("deploy-gway-001-only", "migrate-enrollment", "inspect-enrollment"):
        require(branch.get("protected") is True)
    if mode in ("migrate-enrollment", "inspect-enrollment"):
        require(env.get("GITHUB_WORKFLOW_REF") ==
                "arthexis/gway-remote/.github/workflows/watchtower-enrollment-migrate.yml@refs/heads/main")
        if mode == "migrate-enrollment":
            require(env.get("REQUESTED_MIGRATIONS") == "true" and env.get("REQUESTED_INSPECTION", "false") == "false")
        else:
            require(env.get("REQUESTED_MIGRATIONS") == "false" and env.get("REQUESTED_INSPECTION") == "true")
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
    if mode == "migrate-enrollment":
        return {"sha": target, "attempt": attempt, "deploy": "false",
                "watchtower_deploy": "false", "enrollment_migrate": "true"}
    if mode == "inspect-enrollment":
        return {"sha": target, "attempt": attempt, "deploy": "false",
                "watchtower_deploy": "false", "enrollment_inspect": "true"}
    enabled = "true" if mode == "deploy" else "false"
    if mode == "deploy-gway-001-only":
        stamp = inspection(evidence, target, get, time.time())
        return {"sha": target, "attempt": attempt, "deploy": "true",
                "watchtower_deploy": "false", "inspected_at": stamp}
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
