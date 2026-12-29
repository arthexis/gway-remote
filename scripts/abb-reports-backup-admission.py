"""Hosted only. Verify one exact successful backup attempt before ABB scheduling."""

import hashlib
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


# Reviewed DELETE capture contract, pinned independently of the run number.
PREVIOUS = "7f8fbccc5b828aea09281806ed7ec1aaf770ca5c"
MANIFEST = {
    ".github/workflows/abb-reports-history.yml": "e52140cd92abb26b9fc7c242f5fab7b2dd02caa7cd4a3f5fd008581f62395b10",
    "scripts/abb-reports-history.py": "e221ad02ad653ed4ec9471f927bb884929939ae6f6740504c47d97dda71c7dae",
}


def compatible(origin, sha):
    if origin == sha:
        return
    if origin != PREVIOUS or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Unknown backup revision")
    comparison = json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{REPO}/compare/{origin}...{sha}?per_page=1"],
            timeout=30,
        )
    )
    if (
        comparison["status"] != "ahead"
        or comparison["merge_base_commit"]["sha"] != origin
    ):
        raise ValueError("Backup revision is not an ancestor")
    for path, expected in MANIFEST.items():
        content = subprocess.check_output(
            [
                "gh",
                "api",
                "-H",
                "Accept: application/vnd.github.raw+json",
                f"repos/{REPO}/contents/{path}?ref={origin}",
            ],
            timeout=30,
        )
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Incompatible capture manifest")


def admit(key, sha):
    if not re.fullmatch(r"[1-9][0-9]{0,18}-[1-9][0-9]{0,8}", key):
        raise ValueError("Invalid backup receipt identifier")
    run, attempt = map(int, key.split("-"))
    workflow = api("workflows/" + WORKFLOW)
    endpoint = f"runs/{run}/attempts/{attempt}"
    result = api(endpoint)
    origin = result.get("head_sha")
    compatible(origin, sha)
    expected = dict(
        id=run,
        run_attempt=attempt,
        workflow_id=workflow["id"],
        path=".github/workflows/" + WORKFLOW,
        head_sha=origin,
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

    return origin


if __name__ == "__main__":
    origin = admit(os.environ["BACKUP_RUN"], os.environ["GITHUB_SHA"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"origin={origin}", file=output)
