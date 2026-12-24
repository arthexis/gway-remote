"""Read-only GitHub Health collector for the Gway-001 appliance.

No workflow dispatches or repository mutations. A failed collection never
publishes a healthy snapshot or resolves historical alerts.
"""
import argparse
import http.client
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .github_health import REPOSITORIES
from .github_health_publish import publish_document
from .github_health_episodes import reconcile
from .github_health_prs import reconcile_prs
from .github_health_categories import reconcile_extra
from .github_health_pending import reconcile_pending

API = "https://api.github.com"
CATEGORIES = {"CI_FAILURE_STUCK", "CI_MISSING", "CI_ABNORMALLY_LONG",
              "REVIEW_BLOCKED", "BRANCH_FRESHNESS_BLOCKED",
              "READY_BUT_NOT_MERGING", "STALE_IN_PROGRESS",
              "AUTOMATION_STATE_INCONSISTENCY", "CI_ANOMALY"}


class GitHubReadOnly:
    def __init__(self, token):
        if not token:
            raise ValueError("GITHUB_TOKEN required")
        self.token = token

    def get(self, path):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Invalid API path")
        request = urllib.request.Request(
            API + path, headers={"Authorization": "Bearer " + self.token,
                                 "Accept": "application/vnd.github+json",
                                 "X-GitHub-Api-Version": "2022-11-28",
                                 "User-Agent": "gway-remote-health"})
        # Retry only GETs; never retry authorization or rate-limit responses.
        deadline = time.monotonic() + 30
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("GitHub read retry budget exhausted")
            try:
                with urllib.request.urlopen(request, timeout=min(10, remaining)) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code not in (500, 502, 503, 504) or attempt == 2:
                    raise
                exc.close()
            except (http.client.IncompleteRead, TimeoutError, ConnectionResetError,
                    urllib.error.URLError) as exc:
                if isinstance(exc, urllib.error.URLError) and not isinstance(
                        exc.reason, (TimeoutError, ConnectionResetError)):
                    raise
                if attempt == 2:
                    raise
            delay = 0.5 * (2 ** attempt)
            if time.monotonic() + delay >= deadline:
                raise TimeoutError("GitHub read retry budget exhausted")
            time.sleep(delay)


def _pr_for_sha(api, encoded, sha):
    """Resolve one historical PR by exact head SHA; ambiguous evidence is unknown.

    The commit/pulls endpoint may associate a commit with multiple PRs.
    Its association alone is not proof that the commit is the PR head.
    """
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return None
    matches = {}
    for page in range(1, 4):
        items = api.get("/repos/" + encoded + "/commits/" + sha +
                        "/pulls?per_page=100&page=" + str(page))
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                return None
            number = item.get("number")
            if not isinstance(number, int) or number <= 0:
                return None
            matches[number] = True
        if len(items) < 100:
            break
    else:
        # A truncated response may conceal an additional matching PR.
        return None
    exact = []
    for number in matches:
        detail = api.get("/repos/" + encoded + "/pulls/" + str(number))
        if not isinstance(detail, dict) or detail.get("number") != number:
            return None
        if detail.get("state") not in {"open", "closed"}:
            return None
        head_sha = (detail.get("head") or {}).get("sha")
        if isinstance(head_sha, str) and head_sha.lower() == sha.lower():
            exact.append((number, detail["state"]))
    return exact[0] if len(exact) == 1 else None


def collect(api):
    """Two bounded read-only passes; unknown evidence is never reported healthy."""
    results = []
    findings = []
    for repo in REPOSITORIES:
        encoded = urllib.parse.quote(repo, safe="/")
        pulls = api.get("/repos/" + encoded + "/pulls?state=open&per_page=100")
        runs = api.get("/repos/" + encoded + "/actions/runs?per_page=30")
        if not isinstance(pulls, list) or not isinstance(runs, dict):
            raise ValueError("Unexpected GitHub response for " + repo)
        workflow_runs = runs.get("workflow_runs")
        if not isinstance(workflow_runs, list):
            raise ValueError("Missing workflow runs for " + repo)
        # Pass A: evidence acquisition. Do not classify a PR stuck solely
        # because a check failed or a PR is old: historical persistence and
        # expected automated transitions must first be established.
        for pr in pulls:
            if not isinstance(pr, dict) or "number" not in pr:
                raise ValueError("Incomplete PR evidence")
        # Branch protection identifies required checks; inaccessible protection
        # leaves PR blockers unverified rather than inventing failures.
        required = set()
        try:
            protection = api.get("/repos/" + encoded +
                                 "/branches/main/protection/required_status_checks")
            if isinstance(protection, dict):
                required.update(x for x in protection.get("contexts", []) if isinstance(x, str))
                required.update(x.get("context") for x in protection.get("checks", [])
                                if isinstance(x, dict) and isinstance(x.get("context"), str))
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 404):
                raise
        pr_evidence = []
        for pr in pulls:
            # The list API does not reliably include mergeable_state.
            # Fetch the individual PR before treating mergeability as evidence.
            detail = api.get("/repos/" + encoded + "/pulls/" + str(pr["number"]))
            if not isinstance(detail, dict) or detail.get("number") != pr["number"]:
                raise ValueError("Incomplete PR detail evidence")
            pr = detail
            head = pr.get("head") or {}
            sha = head.get("sha")
            if not isinstance(sha, str) or not sha:
                raise ValueError("Missing PR head SHA")
            checks = api.get("/repos/" + encoded + "/commits/" +
                             urllib.parse.quote(sha, safe="") + "/check-runs?per_page=100")
            if not isinstance(checks, dict) or not isinstance(checks.get("check_runs"), list):
                raise ValueError("Missing head checks")
            head_runs = checks["check_runs"]
            reviews = api.get("/repos/" + encoded + "/pulls/" + str(pr["number"]) +
                              "/reviews?per_page=100")
            if not isinstance(reviews, list):
                raise ValueError("Missing PR review evidence")
            latest_reviews = {}
            for review in reviews:
                user = review.get("user") or {}
                if user.get("login") and review.get("state") in (
                        "APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                    latest_reviews[user["login"]] = review["state"]
            review_blocked = "CHANGES_REQUESTED" in latest_reviews.values()
            age_seconds = None
            if pr.get("updated_at"):
                try:
                    age_seconds = (datetime.now(timezone.utc) -
                        datetime.fromisoformat(pr["updated_at"].replace("Z", "+00:00"))).total_seconds()
                except ValueError:
                    pass
            failing = any(c.get("status") == "completed" and
                          c.get("conclusion") in ("failure", "timed_out", "action_required")
                          for c in head_runs)
            required_failed = any(c.get("name") in required and
                                  c.get("status") == "completed" and
                                  c.get("conclusion") in ("failure", "timed_out", "action_required")
                                  for c in head_runs)
            pending = any(c.get("status") != "completed" for c in head_runs)
            labels = {label.get("name") for label in pr.get("labels", [])
                      if isinstance(label, dict)}
            pr_evidence.append({
                "number": pr["number"], "head_sha": sha,
                "url": pr.get("html_url") or "",
                "draft": pr.get("draft") is True,
                "on_hold": "on-hold" in labels,
                "head_check": "pending" if pending else "failure" if failing else "other",
                # GitHub check-runs alone do not establish branch-protection
                # requirements. Never claim a required-check blocker yet.
                "required_check_verified": required_failed,
                "review_blocked": review_blocked,
                "mergeable_state": pr.get("mergeable_state") or "unknown",
                "age_seconds": age_seconds,
                "required_check_count": len(required),
                "check_count": len(head_runs),
                "checks_pending": pending,
                "checks_failing": failing,
                "missing_required_checks": sorted(required - {
                    c.get("name") for c in head_runs if isinstance(c.get("name"), str)}),
                "auto_merge_enabled": bool(pr.get("auto_merge")),
                "updated_at": pr.get("updated_at"),
            })
        # Pass B: retain failed-run evidence, but never infer root cause from
        # a single failure, nor compare non-equivalent lanes.
        for run in workflow_runs:
            if not isinstance(run, dict) or "id" not in run:
                raise ValueError("Incomplete CI evidence")
            if run.get("status") == "completed" and run.get("conclusion") in (
                    "failure", "timed_out", "action_required"):
                findings.append({
                    "repository": repo, "workflow": run.get("name"),
                    "run_id": run["id"], "conclusion": run["conclusion"],
                    "url": run.get("html_url")})
        lanes = {}
        for run in workflow_runs:
            if run.get("status") != "completed" or run.get("conclusion") is None:
                continue
            workflow, trigger, branch = run.get("name"), run.get("event"), run.get("head_branch")
            if not all(isinstance(v, str) and v for v in (workflow, trigger, branch)):
                continue
            lanes.setdefault((workflow, trigger, branch), []).append({
                "id": run["id"], "conclusion": run["conclusion"],
                "url": run.get("html_url") or "",
                "created_at": run.get("created_at") or "",
                "head_sha": run.get("head_sha"),
                "pull_requests": run.get("pull_requests")})
        ci_lanes = []
        sha_cache = {}
        for (workflow, trigger, branch), lane_runs in lanes.items():
            lane_runs.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
            lane = {"workflow": workflow, "trigger": trigger,
                    "branch": branch, "completed_runs": lane_runs}
            if trigger == "pull_request":
                verified = []
                for run in lane_runs:
                    sha = run.get("head_sha")
                    if sha not in sha_cache:
                        # Exact commit correlation only. No branch-name fallback.
                        sha_cache[sha] = _pr_for_sha(api, encoded, sha)
                    verified.append(sha_cache[sha])
                # A reused branch can contain multiple PRs. Retire only when
                # every observed run belongs to the same exact closed PR.
                if verified and all(item is not None for item in verified):
                    numbers = {item[0] for item in verified}
                    if len(numbers) == 1:
                        lane["pr_lifecycle"] = ("closed" if all(
                            item[1] == "closed" for item in verified) else "open")
            ci_lanes.append(lane)
        pending_runs = [{
            "id": r["id"], "name": r.get("name") or "",
            "event": r.get("event") or "", "branch": r.get("head_branch") or "",
            "status": r.get("status"), "created_at": r.get("created_at") or "",
            "url": r.get("html_url") or ""
        } for r in workflow_runs if r.get("status") in
            {"queued", "waiting", "requested", "in_progress"}]
        results.append({
            "name": repo, "pass_a_checked": True, "pass_b_checked": True,
            "open_pr_count": len(pulls), "recent_run_count": len(workflow_runs),
            "ci_lanes": ci_lanes, "pr_evidence": pr_evidence,
            "pending_runs": pending_runs,
            "completed_run_ids": [r["id"] for r in workflow_runs
                                  if r.get("status") == "completed" and
                                  isinstance(r.get("id"), int)],
            "recent_failed_runs": [f for f in findings if f["repository"] == repo],
        })
    return results


def _stable_evidence(repository):
    """Ignore only elapsed PR age derived from its unchanged source timestamp."""
    evidence = dict(repository)
    if "pr_evidence" in evidence:
        evidence["pr_evidence"] = []
        for row in repository["pr_evidence"]:
            pr = dict(row)
            if (type(pr.get("age_seconds")) in (int, float)
                    and isinstance(pr.get("updated_at"), str)
                    and pr["updated_at"]):
                pr.pop("age_seconds")
            evidence["pr_evidence"].append(pr)
    return json.dumps(evidence, sort_keys=True, separators=(",", ":"))


def store_observation(db_path, completed_at, repositories):
    """Persist changed evidence and alert transitions, not redundant surveys.

    Classifiers still run at every successful observation (including time-based
    threshold crossings). The freshly published snapshot records check freshness.
    Existing historical observations are never removed.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS observations ("
            "completed_at TEXT NOT NULL, repository TEXT NOT NULL, "
            "payload TEXT NOT NULL, PRIMARY KEY(completed_at, repository))")
        # Index only the existing compact keys; avoid scanning the historical
        # payloads on every poll. It is additive and rollback compatible.
        connection.execute(
            "CREATE INDEX IF NOT EXISTS observations_repository_time "
            "ON observations(repository, completed_at DESC)")
        for repo in repositories:
            previous = connection.execute(
                "SELECT payload FROM observations WHERE repository=? "
                "ORDER BY completed_at DESC LIMIT 1", (repo["name"],)).fetchone()
            if previous is not None:
                try:
                    if _stable_evidence(json.loads(previous[0])) == _stable_evidence(repo):
                        continue
                except (ValueError, TypeError, KeyError):
                    # Preserve malformed legacy evidence; do not mistake it
                    # for an equivalent observation.
                    pass
            connection.execute(
                "INSERT INTO observations VALUES (?, ?, ?)",
                (completed_at, repo["name"], json.dumps(repo, sort_keys=True)))
        alerts = reconcile(connection, repositories, completed_at)
        alerts.extend(reconcile_prs(connection, repositories, completed_at))
        alerts.extend(reconcile_extra(connection, repositories, completed_at))
        alerts.extend(reconcile_pending(connection, repositories, completed_at))
        # Only authoritative CI episode transitions; repeated ACTIVE snapshots
        # and unrelated alert categories are not feed events.
        transitions = connection.execute(
            "SELECT id,repository,opened_at,resolved_at,resolution_kind "
            "FROM ci_episodes WHERE opened_at=? OR resolved_at=?",
            (completed_at, completed_at)).fetchall()
    try:
        from .github_health_feed import publish_transitions
        publish_transitions(transitions, completed_at)
    except Exception:
        pass
    return alerts


def check(api, db_path, snapshot_path):
    repositories = collect(api)
    completed_at = datetime.now(timezone.utc).isoformat()
    alerts = store_observation(db_path, completed_at, repositories)
    # Alert classification remains intentionally conservative: evidence-only
    # observations do not count as active or resolved alert episodes.
    snapshot = {"schema_version": 1, "status": "available",
                "completed_at": completed_at, "repositories": repositories,
                "alerts": alerts, "classification_status": "partial_verified_checks"}
    publish_document(snapshot, snapshot_path)
    return snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only appliance GitHub health check")
    parser.add_argument("--db", default=os.environ.get("GWAY_REMOTE_GITHUB_HEALTH_DB",
                        "~/.local/state/gway-remote/github-health.sqlite3"))
    parser.add_argument("--snapshot", default=os.environ.get(
        "GWAY_REMOTE_GITHUB_HEALTH_SNAPSHOT",
        "~/.local/state/gway-remote/github-health.json"))
    args = parser.parse_args(argv)
    check(GitHubReadOnly(os.environ.get("GITHUB_TOKEN")),
          Path(args.db).expanduser(), Path(args.snapshot).expanduser())


if __name__ == "__main__":
    main()
