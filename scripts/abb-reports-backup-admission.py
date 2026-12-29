"""Hosted only. Verify one exact successful backup attempt before ABB scheduling."""

import json
import os
import re
import subprocess

REPO = "arthexis/gway-remote"
WORKFLOW = "abb-reports-history.yml"


def api(path):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{REPO}/actions/{path}"], timeout=30
        )
    )


def admit(key, sha):
    if not re.fullmatch(r"[1-9][0-9]{0,18}-[1-9][0-9]{0,8}", key):
        raise ValueError("Invalid backup receipt identifier")
    run, attempt = map(int, key.split("-"))
    workflow = api("workflows/" + WORKFLOW)
    endpoint = f"runs/{run}/attempts/{attempt}"
    result = api(endpoint)
    expected = dict(
        id=run,
        run_attempt=attempt,
        workflow_id=workflow["id"],
        path=".github/workflows/" + WORKFLOW,
        head_sha=sha,
        head_branch="main",
        event="workflow_dispatch",
        status="completed",
        conclusion="success",
        display_title="ABB Reports history backup",
    )
    if (
        any(result.get(k) != v for k, v in expected.items())
        or result["repository"]["full_name"] != REPO
        or result["head_repository"]["full_name"] != REPO
        or result["actor"]["login"] != "arthexis"
        or result["triggering_actor"]["login"] != "arthexis"
    ):
        raise ValueError("Backup attempt not admitted")
    # A skipped job can coexist with a successful workflow conclusion.
    jobs = api(endpoint + "/jobs")["jobs"]
    if not any(
        j["name"] == "maintenance"
        and j["status"] == "completed"
        and j["conclusion"] == "success"
        and "ocpp-abb-1" in j["labels"]
        for j in jobs
    ):
        raise ValueError("No successful ABB backup job")


if __name__ == "__main__":
    admit(os.environ["BACKUP_RUN"], os.environ["GITHUB_SHA"])
