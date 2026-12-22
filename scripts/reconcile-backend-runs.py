"""Read-only operator check of two main-push backend runs. Never dispatch."""
import argparse
import json
import re
import subprocess

REPO = "arthexis/gway-remote"
WORKFLOW = ".github/workflows/deploy-backend.yml"


def read(path):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET",
         f"repos/{REPO}/{path}"], timeout=15, check=True, capture_output=True)
    return json.loads(result.stdout)


def require(condition):
    if not condition:
        raise ValueError("insufficient evidence")


def run_evidence(run_id, get):
    require(type(run_id) is int and run_id > 0)
    run = get(f"actions/runs/{run_id}")
    require(run["id"] == run_id and run["repository"]["full_name"] == REPO
            and run["head_repository"]["full_name"] == REPO
            and run["event"] == "push" and run["head_branch"] == "main"
            and run["path"] == WORKFLOW and run["status"] == "completed"
            and re.fullmatch("[0-9a-f]{40}", run["head_sha"]))
    attempt = run["run_attempt"]
    require(type(attempt) is int and attempt > 0)
    page = get(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = {job["name"]: job for job in page["jobs"]}
    require(len(jobs) == len(page["jobs"]) == page["total_count"])
    for job in jobs.values():
        require(job["run_id"] == run_id and job["head_sha"] == run["head_sha"]
                and job["status"] == "completed" and job.get("run_attempt", attempt) == attempt)
    return run, jobs


def step(job, name, expected):
    require([s["conclusion"] for s in job["steps"] if s["name"] == name] == [expected])


def installed(jobs):
    require(jobs["deploy-local"]["conclusion"] == "success")
    step(jobs["deploy-local"], "Run bash scripts/deploy-backend-local.sh", "success")
    remote = [jobs["deploy-watchtower-" + lane] for lane in ("parallel", "sequential")]
    require(sorted(job["conclusion"] for job in remote) == ["skipped", "success"])
    step(next(job for job in remote if job["conclusion"] == "success"),
         "Run bash scripts/deploy-backend-watchtower.sh", "success")


def reconcile(previous, successor, get=read):
    old, prior = run_evidence(previous, get)
    require(old["conclusion"] == "failure" and prior["verify"]["conclusion"] == "failure")
    require(all(job["conclusion"] in ("success", "skipped")
                for name, job in prior.items() if name != "verify"))
    installed(prior)
    step(prior["verify"], "Require current main revision", "failure")
    step(prior["verify"], "Run bash scripts/deploy-backend-verify.sh", "skipped")
    new, later = run_evidence(successor, get)
    require(new["workflow_id"] == old["workflow_id"] and new["run_number"] > old["run_number"]
            and new["conclusion"] == "success" and later["verify"]["conclusion"] == "success")
    require(all(job["conclusion"] in ("success", "skipped") for job in later.values()))
    installed(later)
    step(later["verify"], "Require current main revision", "success")
    step(later["verify"], "Run bash scripts/deploy-backend-verify.sh", "success")
    base, head = old["head_sha"], new["head_sha"]
    require(base != head)
    comparison = get(f"compare/{base}...{head}?per_page=1")
    require(comparison["status"] == "ahead" and comparison["merge_base_commit"]["sha"] == base)
    return {"status": "verified_successor", "original_verified": False,
            "original_run": previous, "original_sha": base, "original_attempt": old["run_attempt"],
            "verified_run": successor, "verified_sha": head, "verified_attempt": new["run_attempt"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=int)
    parser.add_argument("successor", type=int)
    args = parser.parse_args()
    try:
        report = reconcile(args.previous, args.successor)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print(json.dumps({"status": "unresolved", "action": "inspect_runs_and_receipts"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
