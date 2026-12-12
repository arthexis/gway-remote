"""Read-only exact-main admission for the ABB Arthexis deployment workflow."""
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


def admit(get=api):
    head = get("branches/main")["commit"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("invalid main revision")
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
    if get("branches/main")["commit"]["sha"] != head:
        return None
    return head


if __name__ == "__main__":
    head = admit()
    if head:
        print(head)
