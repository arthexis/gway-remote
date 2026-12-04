import unittest
from unittest.mock import patch

from gway_remote.agent_ops_adapter import AgentOpsError
from gway_remote.mobile import commands, execute


class AgentAssignmentsPagingTests(unittest.TestCase):
    def test_new_assignment_routes_are_read_only_and_old_list_still_works(self):
        rows = {item["name"]: item for item in commands()}
        self.assertTrue(all(rows[name]["read_only"] for name in (
            "agent-issues", "agent-issues-page", "agent-history")))
        result = {"data": {"issues": [], "next_cursor": "empty-page-continuation"}}
        with patch("gway_remote.agent_ops_adapter._run", return_value=result) as run:
            self.assertEqual(execute("agent-issues-page", {}), result)
            run.assert_called_once_with(["issues-page", "--limit", "25"])
            run.reset_mock()
            self.assertEqual(execute("agent-issues-page", {"limit": 2, "cursor": "next-1"}), result)
            run.assert_called_once_with(["issues-page", "--limit", "2", "--cursor=next-1"])

    def test_page_rejects_invalid_arguments_before_cli(self):
        for args in (
            {"limit": True}, {"limit": 51}, {"limit": 0}, {"limit": "25"},
            {"cursor": "-- flag"}, {"cursor": "a" * 769}, {"cursor": None},
            {"node": "gway-002"},
        ):
            with self.subTest(args=args), patch("gway_remote.agent_ops_adapter._run") as run:
                with self.assertRaises(ValueError):
                    execute("agent-issues-page", args)
                run.assert_not_called()

    def test_page_fails_closed_on_unbounded_response(self):
        with patch("gway_remote.agent_ops_adapter._run", return_value={
            "data": {"issues": [{}] * 26, "next_cursor": None},
        }), self.assertRaisesRegex(AgentOpsError, "agent_invalid_contract"):
            execute("agent-issues-page", {"limit": 25})

    def test_recent_history_is_scoped_and_does_not_export_execution_details(self):
        with patch("gway_remote.target_export.export_targets",
                   return_value={"targets": [{"repository": "arthexis/gway-remote"}]}), patch(
            "gway_remote.agent_ops_adapter._run", return_value={"data": {"executions": [
                {"issue": "arthexis/gway-remote#18", "state": "finished", "at": "2026-01-01T00:00:00Z",
                 "artifact": "internal"},
                {"issue": "arthexis/other#19", "state": "accepted"},
            ]}}) as run:
            result = execute("agent-history", {"limit": 50})
        run.assert_called_once_with(["history", "--limit", "50"])
        self.assertEqual(result, {"data": {"executions": [
            {"issue": "arthexis/gway-remote#18", "state": "finished", "at": "2026-01-01T00:00:00Z"},
        ]}})
