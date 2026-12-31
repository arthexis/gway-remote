"""Read-only exact-main admission for the ABB Arthexis deployment workflow."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import urllib.parse
import urllib.request

REPO = "arthexis/arthexis"
WORKFLOWS = ("python-quality.yml", "python-package.yml",
             "python-compatibility.yml", "secret-scan.yml")
SHA = re.compile(r"[a-f0-9]{40}")


def api(path, query=None):
    url = "https://api.github.com/repos/" + REPO + "/" + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as response:
        return json.load(response)


OWNER = 780437
REPOSITORY = 1352560928
APP = 15368
QUALITY = "python / Quality"
PACKAGE = "python / Package"
COMPAT = "python / Python compatibility"
TEST = "Tests (Python 3.12)"
INSTALL = "python / Clean install"
JOBS = {
    WORKFLOWS[0]: {QUALITY},
    WORKFLOWS[1]: {PACKAGE, INSTALL},
    WORKFLOWS[2]: {"Classify test scope", TEST, COMPAT},
    WORKFLOWS[3]: {"gitleaks"},
}


def require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent release evidence")


def official(repo):
    return repo["id"] == REPOSITORY and repo["full_name"] == REPO


def instant(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(stamp.tzinfo is not None)
    return stamp


def unique(rows):
    require(len(rows) == 1)
    return rows[0]


def complete(page, key):
    rows = page[key]
    require(len(rows) == page["total_count"] < 100)
    return rows


def success(row, sha):
    return (row["head_sha"] == sha and row["status"] == "completed"
            and row["conclusion"] == "success")


def rules(get):
    active = get("rules/branches/main", {"per_page": 100})
    require(len(active) < 100)
    pull = unique([r["parameters"] for r in active if r["type"] == "pull_request"])
    # Owner merge is the explicit decision under the current zero-review rule.
    # Never silently reinterpret a new approval policy.
    require(pull["required_approving_review_count"] == 0)
    policy = unique([r["parameters"] for r in active if r["type"] == "required_status_checks"])
    require(policy["strict_required_status_checks_policy"] is True)
    checks = policy["required_status_checks"]
    require(len(checks) == 3 and {(c["context"], c["integration_id"]) for c in checks}
            == {(name, APP) for name in (QUALITY, PACKAGE, COMPAT)})


def merged_pr(get, target):
    linked = unique(get(f"commits/{target}/pulls", {"per_page": 100}))
    pr = get(f"pulls/{linked['number']}")
    require(pr["number"] == linked["number"] and pr["merged"] is True
            and pr["merge_commit_sha"] == target and pr["merged_by"]["id"] == OWNER
            and pr["base"]["ref"] == "main" and official(pr["base"]["repo"])
            and official(pr["head"]["repo"]))
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    require(SHA.fullmatch(base) and SHA.fullmatch(head) and len({base, head, target}) == 3)
    merged = get(f"git/commits/{target}")
    tested = get(f"git/commits/{head}")
    require(merged["sha"] == target and tested["sha"] == head
            and [p["sha"] for p in merged["parents"]] in ([base], [base, head])
            and SHA.fullmatch(merged["tree"]["sha"]) and merged["tree"] == tested["tree"])
    comparison = get(f"compare/{base}...{head}", {"per_page": 1})
    require(comparison["merge_base_commit"]["sha"] == base)
    return pr


def snapshot(get, head):
    return complete(get(f"commits/{head}/check-runs",
                        {"filter": "all", "per_page": 100}), "check_runs")


def verify(get, target):
    rules(get)
    pr = merged_pr(get, target)
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    merged = instant(pr["merged_at"])
    now = datetime.now(timezone.utc)
    require(now - timedelta(days=7) <= merged <= now)
    marker = f"Reusable full CI v1 PR {pr['number']} {base} {head}"
    checks = snapshot(get, head)
    for workflow, names in JOBS.items():
        page = get(f"actions/workflows/{workflow}/runs",
                   {"head_sha": head, "event": "pull_request", "per_page": 100})
        run = unique(complete(page, "workflow_runs"))
        require(success(run, head) and run["event"] == "pull_request"
                and run["head_branch"] == pr["head"]["ref"]
                and run["path"] == ".github/workflows/" + workflow
                and official(run["repository"]) and official(run["head_repository"])
                and instant(pr["created_at"]) <= instant(run["created_at"])
                <= instant(run["updated_at"]) <= merged)
        # GitHub can clear pull_requests after the merge. The successful
        # step markers below bind the exact number, base and tested head.
        if run["pull_requests"]:
            require(unique(run["pull_requests"])["number"] == pr["number"])
        rid, attempt = run["id"], run["run_attempt"]
        page = get(f"actions/runs/{rid}/attempts/{attempt}/jobs", {"per_page": 100})
        jobs = complete(page, "jobs")
        require(len(jobs) == len(names) and {j["name"] for j in jobs} == names)
        for job in jobs:
            name = job["name"]
            check = unique([c for c in checks if c["name"] == name])
            require(success(job, head) and success(check, head)
                    and job["run_id"] == rid and job["run_attempt"] == attempt
                    and check["id"] == job["id"] and check["app"]["id"] == APP
                    and check["details_url"] == f"https://github.com/{REPO}/actions/runs/{rid}/job/{job['id']}"
                    and now - timedelta(days=7) <= instant(job["completed_at"]) <= merged
                    and instant(check["completed_at"]) <= merged)
            if name in {QUALITY, PACKAGE, INSTALL, TEST, "gitleaks"}:
                successful = [s["name"] for s in job["steps"] if s["conclusion"] == "success"]
                if name == "gitleaks":
                    require(successful.count("Scan pull request commits") == 1)
                    if marker not in successful:
                        # Pre-cutover PRs still require the original four push runs.
                        require(push_verified(get, target))
                else:
                    require(successful.count(marker) == 1)
    require(snapshot(get, head) == checks)
    rules(get)


def push_verified(get, head):
    for workflow in WORKFLOWS:
        result = get("actions/workflows/" + workflow + "/runs",
                     {"head_sha": head, "branch": "main", "event": "push", "per_page": 20})
        rows = result["workflow_runs"]
        if not rows:
            return None
        run = max(rows, key=lambda row: row["id"])
        if (run["head_sha"] != head or run["head_branch"] != "main"
                or run["event"] != "push" or run["path"] != ".github/workflows/" + workflow
                or run["status"] != "completed" or run["conclusion"] != "success"):
            return None
    return True


def admit(get=api):
    try:
        head = get("branches/main")["commit"]["sha"]
        require(SHA.fullmatch(head))
        verify(get, head)
        if get("branches/main")["commit"]["sha"] == head:
            return head
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


if __name__ == "__main__":
    head = admit()
    if head:
        print(head)
