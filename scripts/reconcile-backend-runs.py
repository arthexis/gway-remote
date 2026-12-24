"""Read-only operator inspection and reconciliation of protected main backend runs. Never dispatch."""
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


def run_evidence(run_id, get, *, requested_attempt=None):
    require(type(run_id) is int and run_id > 0)
    path = f"actions/runs/{run_id}"
    if requested_attempt is not None:
        require(type(requested_attempt) is int and requested_attempt > 0)
        path += f"/attempts/{requested_attempt}"
    run = get(path)
    require(run["id"] == run_id and run["repository"]["full_name"] == REPO
            and run["head_repository"]["full_name"] == REPO
            and run["event"] in ("push", "workflow_dispatch") and run["head_branch"] == "main"
            and run["path"] == WORKFLOW and run["status"] == "completed"
            and re.fullmatch("[0-9a-f]{40}", run["head_sha"]))
    attempt = run["run_attempt"]
    require(type(attempt) is int and attempt > 0)
    require(requested_attempt is None or attempt == requested_attempt)
    page = get(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = {job["name"]: job for job in page["jobs"]}
    require(len(jobs) == len(page["jobs"]) == page["total_count"])
    for job in jobs.values():
        job_attempt = job.get("run_attempt", attempt if requested_attempt is None else None)
        require(type(job_attempt) is int and job_attempt == attempt)
        require(job["run_id"] == run_id and job["head_sha"] == run["head_sha"]
                and job["status"] == "completed")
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
    # Historical runs required live main; newer runs validate hosted admission.
    # Exactly one recognized guard must have succeeded, never an ambiguous pair.
    guards = [s["name"] for s in later["verify"]["steps"] if s["name"] in
              ("Require current main revision", "Verify admitted local revision")]
    require(len(guards) == 1)
    step(later["verify"], guards[0], "success")
    step(later["verify"], "Run bash scripts/deploy-backend-verify.sh", "success")
    base, head = old["head_sha"], new["head_sha"]
    require(base != head)
    comparison = get(f"compare/{base}...{head}?per_page=1")
    require(comparison["status"] == "ahead" and comparison["merge_base_commit"]["sha"] == base)
    return {"status": "verified_successor", "original_verified": False,
            "original_run": previous, "original_sha": base, "original_attempt": old["run_attempt"],
            "verified_run": successor, "verified_sha": head, "verified_attempt": new["run_attempt"]}


def phase_evidence(job, script):
    """Report only what Actions recorded, independently of host state."""
    outcome = job["conclusion"]
    require(outcome in ("success", "failure", "cancelled", "timed_out", "skipped",
                        "stale", "action_required", "neutral", "startup_failure"))
    matches = [s for s in job.get("steps") or []
               if s["name"] == f"Run bash scripts/deploy-backend-{script}.sh"]
    require(len(matches) <= 1)
    result = "unknown"
    if matches:
        conclusion = matches[0].get("conclusion")
        if conclusion in ("success", "skipped", "failure", "cancelled", "timed_out"):
            result = conclusion
    require(outcome != "success" or result == "success")
    require(outcome != "skipped" or result in ("skipped", "unknown"))
    return {"job": outcome, "script": result}


def check_skip(run_id, get=read):
    """Confirm the hosted skip pattern without granting deployment credit."""
    run, jobs = run_evidence(run_id, get)
    # A later attempt cannot rule out host activity in an earlier attempt.
    require(run["event"] == "push" and run["conclusion"] == "success" and run["run_attempt"] == 1)
    hosted = {
        "Classify push impact (hosted, read-only)": "Evaluate complete push range (fail closed)",
        "Deployment execution summary": "Publish deployment outcomes",
    }
    skipped = {"watchtower-baseline", "Verify deployment compatibility", "deploy-local",
               "deploy-watchtower-parallel", "deploy-watchtower-sequential", "verify"}
    require(set(jobs) == skipped | set(hosted))
    for name, job in jobs.items():
        require(job["run_attempt"] == 1)
        if name in hosted:
            require(job["conclusion"] == "success")
            step(job, hosted[name], "success")
        else:
            require(job["conclusion"] == "skipped" and not job.get("steps"))
    return {"status": "backend_jobs_skipped", "run": run_id, "sha": run["head_sha"],
            "attempt": 1, "deployment_verified": False}


def inspect_run(run_id, get=read, *, attempt=None):
    run, jobs = run_evidence(run_id, get, requested_attempt=attempt)
    require(run["conclusion"] in ("failure", "cancelled", "timed_out", "stale"))
    local = phase_evidence(jobs["deploy-local"], "local")
    remote = {lane: phase_evidence(jobs["deploy-watchtower-" + lane], "watchtower")
              for lane in ("parallel", "sequential")}
    verification = phase_evidence(jobs["verify"], "verify")
    checks = []
    if local["job"] != "skipped" and local["script"] != "skipped":
        checks.append("compare_001_controller_receipt_and_active_mcp_revision")
    if any(item["job"] != "skipped" and item["script"] != "skipped"
           for item in remote.values()):
        checks.append("inspect_watchtower_supervisor_journal_claims_and_active_revision")
    if run["run_attempt"] > 1:
        checks.append("inspect_prior_attempts_on_both_hosts")
    return {"status": "unresolved", "run": run_id, "attempt": run["run_attempt"],
            "sha": run["head_sha"], "gway-001": local, "watchtower": remote,
            "verify": verification, "checks": checks + ["inspect_admission_and_joint_verification"],
            "action": "do_not_replay"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=int)
    parser.add_argument("successor", type=int, nargs="?")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspect", action="store_true",
                      help="inspect one interrupted run without granting acceptance")
    mode.add_argument("--check-skip", action="store_true",
                      help="confirm skipped backend jobs on a single-attempt push")
    parser.add_argument("--attempt", type=int, help="inspect this failed attempt even after a rerun")
    args = parser.parse_args()
    if args.attempt is not None and (not args.inspect or args.attempt < 1):
        parser.error("--attempt requires --inspect and a positive attempt number")
    if (args.inspect or args.check_skip) != (args.successor is None):
        parser.error("supply two runs, --inspect RUN_ID or --check-skip RUN_ID")
    try:
        if args.inspect:
            print(json.dumps(inspect_run(args.previous, attempt=args.attempt), sort_keys=True))
            return 1
        if args.check_skip:
            report = check_skip(args.previous)
        else:
            report = reconcile(args.previous, args.successor)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print(json.dumps({"status": "unresolved", "action": "inspect_runs_and_receipts"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
