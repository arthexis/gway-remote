"""Read-only, exact-revision admission for the AgentOps 001 deployment.

No checkout, installer, receipt mutation or node operation lives here.
The caller must hold the existing appliance lock and use the admitted SHA
with the canonical installer. A receipt is not permission to deploy later.
"""
from __future__ import annotations

import re

from .github_state import ci_for_head, main_head

REPOSITORY = "arthexis/gway-agent-ops"
NODE = "gway-001"
WORKFLOW_ID = 382841917
WORKFLOW_PATH = ".github/workflows/python.yml"
_SHA = re.compile(r"[0-9a-f]{40}")


def _sha(value):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError("invalid AgentOps main SHA")
    return value


def _repo(value):
    return value.get("full_name") if isinstance(value, dict) else None


def _latest_run(data, sha):
    if type(data) is not dict or type(data.get("workflow_runs")) is not list:
        raise ValueError("invalid AgentOps workflow evidence")
    runs = data["workflow_runs"]
    # Don't make a decision from a truncated list of matching attempts.
    if type(data.get("total_count")) is not int or data["total_count"] != len(runs):
        raise ValueError("incomplete AgentOps workflow evidence")
    matches = []
    for run in runs:
        if (type(run) is not dict or run.get("head_sha") != sha
                or run.get("event") != "push" or run.get("head_branch") != "main"
                or run.get("workflow_id") != WORKFLOW_ID or run.get("path") != WORKFLOW_PATH
                or _repo(run.get("repository")) != REPOSITORY
                or _repo(run.get("head_repository")) != REPOSITORY
                or any(type(run.get(key)) is not int or run[key] <= 0
                       for key in ("id", "run_number", "run_attempt"))):
            # The API endpoint is already filtered. An unexpected item is
            # ambiguous evidence, not something to silently discard.
            raise ValueError("untrusted AgentOps workflow evidence")
        matches.append(run)
    if not matches:
        return None
    def order(run):
        return run["run_number"], run["run_attempt"]

    latest = max(matches, key=order)
    if sum(order(run) == order(latest) for run in matches) != 1:
        raise ValueError("ambiguous AgentOps workflow evidence")
    return latest


def check(client, *, node=NODE, expected_sha=None):
    """Return a finite decision and the exact upstream run used as evidence."""
    if node != NODE:
        raise ValueError("AgentOps automatic deployment only supports gway-001")
    if expected_sha is not None:
        _sha(expected_sha)
    sha = _sha(main_head(client, REPOSITORY))
    result = {"repository": REPOSITORY, "node": NODE, "sha": sha, "ci_run_id": None}
    if expected_sha is not None and expected_sha != sha:
        return {**result, "status": "superseded"}
    if ci_for_head(client, REPOSITORY, sha) != "success":
        return {**result, "status": "merged_pr_ci_not_green"}
    endpoint = (f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW_ID}/runs"
                f"?branch=main&event=push&head_sha={sha}&per_page=100")
    run = _latest_run(client.get(endpoint), sha)
    if run is None:
        return {**result, "status": "main_ci_missing"}
    result["ci_run_id"] = run["id"]
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return {**result, "status": "main_ci_not_green"}
    if _sha(main_head(client, REPOSITORY)) != sha:
        return {**result, "status": "superseded"}
    return {**result, "status": "ready"}
