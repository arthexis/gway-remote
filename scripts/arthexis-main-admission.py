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


def positive(value):
    require(type(value) is int and value > 0)
    return value


def official(repo):
    return positive(repo["id"]) == REPOSITORY and repo["full_name"] == REPO


def instant(value):
    require(isinstance(value, str))
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(stamp.tzinfo is not None)
    return stamp


def unique(rows):
    require(isinstance(rows, list) and len(rows) == 1)
    return rows[0]


def complete(page, key):
    rows = page[key]
    require(isinstance(rows, list) and len(rows) == positive(page["total_count"]) < 100)
    return rows


def success(row, sha):
    return (row["head_sha"] == sha and row["status"] == "completed"
            and row["conclusion"] == "success")


def rules(get):
    active = get("rules/branches/main", {"per_page": 100})
    require(isinstance(active, list) and len(active) < 100)
    pull = unique([r["parameters"] for r in active if r["type"] == "pull_request"])
    # Owner merge is the explicit decision under the current zero-review rule.
    # Never silently reinterpret a new approval policy.
    count = pull["required_approving_review_count"]
    require(type(count) is int and count == 0)
    policy = unique([r["parameters"] for r in active if r["type"] == "required_status_checks"])
    require(policy["strict_required_status_checks_policy"] is True)
    checks = policy["required_status_checks"]
    require(isinstance(checks, list) and len(checks) == 3
            and {(c["context"], positive(c["integration_id"])) for c in checks}
            == {(name, APP) for name in (QUALITY, PACKAGE, COMPAT)})


def merged_pr(get, target):
    linked = unique(get(f"commits/{target}/pulls", {"per_page": 100}))
    number = positive(linked["number"])
    pr = get(f"pulls/{number}")
    require(positive(pr["number"]) == number and pr["merged"] is True
            and pr["merge_commit_sha"] == target and positive(pr["merged_by"]["id"]) == OWNER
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


TREE_STEP = "Verify tested tree eligibility"
REQUIRED = {
    QUALITY: ("Install actionlint", "GitHub Actions workflow lint"),
    PACKAGE: ("Install build tooling", "Build distributions", "Check distributions exist",
              "Clean wheel install", "Installed package smoke check"),
    INSTALL: ("Install into an empty data directory", "Verify the installed schema"),
    "Classify test scope": ("Determine test scope",),
    TEST: ("Install test runtime", "Compile rebuilt source", "Django startup check",
           "Run test suite", "Require all validation checks"),
    COMPAT: ("Require all Python versions",),
    "gitleaks": ("Install Gitleaks", "Scan pull request commits"),
}
# Only manual, version-only and legacy push paths are inactive on full PRs.
INACTIVE = {
    "Fence label-driven CI to its requested commit": set(REQUIRED) - {COMPAT},
    "Validate version-only PR": {QUALITY, PACKAGE, TEST, "gitleaks"},
    "Reconcile equivalent pre-merge CI": {QUALITY, PACKAGE, INSTALL, "Classify test scope"},
    "Scan current tree": {"gitleaks"},
    "Scan pushed commits": {"gitleaks"},
}


def verify_steps(job, marker, start, end):
    name = job["name"]
    seen = set()
    successful = []
    for step in job["steps"]:
        label = step["name"]
        require(isinstance(label, str) and label and label not in seen
                and step["status"] == "completed")
        seen.add(label)
        if label in INACTIVE:
            require(name in INACTIVE[label] and step["conclusion"] == "skipped")
            continue
        require(step["conclusion"] == "success"
                and start <= instant(step["started_at"]) <= instant(step["completed_at"]) <= end)
        if label.startswith("Reusable full CI"):
            require(label == marker)
        successful.append(label)
    expected = REQUIRED[name]
    legacy = name == "gitleaks" and marker not in seen and TREE_STEP not in seen
    if legacy:
        require("Scan pushed commits" in seen)
    elif name in {QUALITY, PACKAGE, INSTALL, TEST, "gitleaks"}:
        expected += (TREE_STEP, marker)
    else:
        require(marker not in seen)
    require(tuple(s for s in successful if s in expected) == expected)
    return legacy


def verify(get, target):
    rules(get)
    pr = merged_pr(get, target)
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    merged = instant(pr["merged_at"])
    now = datetime.now(timezone.utc)
    require(now - timedelta(days=7) <= merged <= now)
    marker = f"Reusable full CI v1 PR {pr['number']} {base} {head}"
    checks = snapshot(get, head)
    runs_seen, jobs_seen = set(), set()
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
        require(isinstance(run["pull_requests"], list))
        if run["pull_requests"]:
            require(positive(unique(run["pull_requests"])["number"]) == pr["number"])
        rid, attempt = positive(run["id"]), positive(run["run_attempt"])
        require(rid not in runs_seen)
        runs_seen.add(rid)
        page = get(f"actions/runs/{rid}/attempts/{attempt}/jobs", {"per_page": 100})
        jobs = complete(page, "jobs")
        require(len(jobs) == len(names) and {j["name"] for j in jobs} == names)
        for job in jobs:
            name = job["name"]
            check = unique([c for c in checks if c["name"] == name])
            jid = positive(job["id"])
            require(jid not in jobs_seen)
            jobs_seen.add(jid)
            url = f"https://github.com/{REPO}/actions/runs/{rid}/job/{jid}"
            start, end = instant(job["started_at"]), instant(job["completed_at"])
            require(success(job, head) and success(check, head)
                    and positive(job["run_id"]) == rid and positive(job["run_attempt"]) == attempt
                    and positive(check["id"]) == jid and positive(check["app"]["id"]) == APP
                    and check["details_url"] == job["html_url"] == url
                    and instant(run["created_at"]) <= start <= end <= instant(run["updated_at"])
                    and now - timedelta(days=7) <= start
                    and instant(check["started_at"]) == start
                    and instant(check["completed_at"]) == end)
            if verify_steps(job, marker, start, end):
                require(push_verified(get, target))
    require(snapshot(get, head) == checks)
    rules(get)


def push_verified(get, head):
    for workflow in WORKFLOWS:
        result = get("actions/workflows/" + workflow + "/runs",
                     {"head_sha": head, "branch": "main", "event": "push", "per_page": 20})
        rows = result["workflow_runs"]
        if not rows:
            return None
        run = max(rows, key=lambda row: positive(row["id"]))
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
