from unittest.mock import patch

import pytest

from gway_remote.agent_ops_adapter import AgentOpsError
from gway_remote.mobile import commands, execute


def test_new_assignment_routes_are_read_only_and_old_list_still_works():
    rows = {item["name"]: item for item in commands()}
    assert all(rows[name]["read_only"] for name in (
        "agent-issues", "agent-issues-page", "agent-history"))
    result = {"data": {"issues": [], "next_cursor": "empty-page-continuation"}}
    with patch("gway_remote.agent_ops_adapter._run", return_value=result) as run:
        assert execute("agent-issues-page", {}) == result
        run.assert_called_once_with(["issues-page", "--limit", "25"])
        run.reset_mock()
        assert execute("agent-issues-page", {"limit": 2, "cursor": "next-1"}) == result
        run.assert_called_once_with(["issues-page", "--limit", "2", "--cursor=next-1"])


@pytest.mark.parametrize("args", [{"limit": True}, {"limit": 51}, {"limit": 0},
                                  {"limit": "25"}, {"cursor": "-- flag"}, {"cursor": "a" * 769},
                                  {"cursor": None}, {"node": "gway-002"}])
def test_page_rejects_invalid_arguments_before_cli(args):
    with patch("gway_remote.agent_ops_adapter._run") as run, pytest.raises(ValueError):
        execute("agent-issues-page", args)
    run.assert_not_called()


def test_page_fails_closed_on_unbounded_response():
    with patch("gway_remote.agent_ops_adapter._run", return_value={
        "data": {"issues": [{}] * 26, "next_cursor": None},
    }), pytest.raises(AgentOpsError, match="agent_invalid_contract"):
        execute("agent-issues-page", {"limit": 25})


def test_recent_history_is_scoped_and_does_not_export_execution_details():
    with patch("gway_remote.target_export.export_targets",
               return_value={"targets": [{"repository": "arthexis/gway-remote"}]}), patch(
        "gway_remote.agent_ops_adapter._run", return_value={"data": {"executions": [
            {"issue": "arthexis/gway-remote#18", "state": "finished", "at": "2026-01-01T00:00:00Z",
             "artifact": "internal"},
            {"issue": "arthexis/other#19", "state": "accepted"},
        ]}}) as run:
        result = execute("agent-history", {"limit": 50})
    run.assert_called_once_with(["history", "--limit", "50"])
    assert result == {"data": {"executions": [
        {"issue": "arthexis/gway-remote#18", "state": "finished", "at": "2026-01-01T00:00:00Z"},
    ]}}
