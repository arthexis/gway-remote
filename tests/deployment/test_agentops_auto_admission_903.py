from unittest.mock import Mock

import pytest

from gway_remote import agentops_auto_admission as admission

SHA = "a" * 40
NEW = "b" * 40


def workflow(**changes):
    return {
        "head_sha": SHA, "head_branch": "main", "event": "push", "id": 7,
        "workflow_id": admission.WORKFLOW_ID, "path": admission.WORKFLOW_PATH,
        "repository": {"full_name": admission.REPOSITORY},
        "head_repository": {"full_name": admission.REPOSITORY},
        "run_number": 2, "run_attempt": 1, "status": "completed",
        "conclusion": "success", **changes,
    }


def github(runs, *, heads=(SHA, SHA), total=None, pr_status="success"):
    answers = iter(heads)
    expected_filter = f"?branch=main&event=push&head_sha={SHA}&per_page=100"

    def get(path):
        base = f"repos/{admission.REPOSITORY}/"
        if path == base + "branches/main":
            return {"commit": {"sha": next(answers)}}
        if path == base + f"actions/workflows/{admission.WORKFLOW_ID}/runs" + expected_filter:
            return {"workflow_runs": runs, "total_count": len(runs) if total is None else total}
        if path == base + f"commits/{SHA}/pulls":
            return [{"merged_at": "2026-12-05T06:30:00Z", "merge_commit_sha": SHA,
                     "base": {"ref": "main", "repo": {"full_name": admission.REPOSITORY}},
                     "head": {"sha": NEW, "repo": {"full_name": admission.REPOSITORY}}, "number": 189}]
        if path == base + f"actions/runs?event=pull_request&head_sha={NEW}&per_page=100":
            return {"workflow_runs": [{"event": "pull_request", "head_sha": NEW,
                                       "status": "completed", "conclusion": pr_status}]}
        raise AssertionError(path)

    return Mock(get=Mock(side_effect=get))


def test_exact_main_push_ci_and_approved_merge_are_required():
    assert admission.check(github([workflow()]), expected_sha=SHA) == {
        "repository": admission.REPOSITORY, "node": "gway-001", "sha": SHA,
        "ci_run_id": 7, "status": "ready",
    }


@pytest.mark.parametrize("runs,status", [
    ([], "main_ci_missing"),
    ([workflow(status="queued", conclusion=None)], "main_ci_not_green"),
    ([workflow(), workflow(run_attempt=2, conclusion="failure")], "main_ci_not_green"),
    ([workflow(), workflow(run_number=3, status="in_progress", conclusion=None)], "main_ci_not_green"),
])
def test_no_fallback_to_an_older_green_run(runs, status):
    assert admission.check(github(runs))["status"] == status


@pytest.mark.parametrize("changes", [
    {"event": "pull_request"}, {"head_branch": "other"}, {"head_sha": NEW},
    {"workflow_id": 1}, {"path": ".github/workflows/other.yml"},
    {"repository": {"full_name": "fork/gway-agent-ops"}},
    {"head_repository": {"full_name": "fork/gway-agent-ops"}},
])
def test_mismatched_workflow_metadata_fails_closed(changes):
    with pytest.raises(ValueError, match="untrusted"):
        admission.check(github([workflow(**changes)]))


def test_rejects_bad_target_before_github_and_superseded_at_both_boundaries():
    client = Mock()
    with pytest.raises(ValueError, match="only supports"):
        admission.check(client, node="gway-005")
    client.get.assert_not_called()
    assert admission.check(github([], heads=(NEW,)), expected_sha=SHA)["status"] == "superseded"
    assert admission.check(github([workflow()], heads=(SHA, NEW)))["status"] == "superseded"


def test_rejects_missing_merge_ci_truncation_and_ambiguous_evidence():
    assert admission.check(github([workflow()], pr_status="failure"))["status"] == "merged_pr_ci_not_green"
    with pytest.raises(ValueError, match="incomplete"):
        admission.check(github([workflow()], total=2))
    with pytest.raises(ValueError, match="ambiguous"):
        admission.check(github([workflow(), workflow(id=8)]))
