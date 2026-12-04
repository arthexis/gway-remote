import io
import json
import unittest
from unittest.mock import Mock, patch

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

    def test_owner_history_uses_accepted_receipts_not_appliance_targets(self):
        with patch("gway_remote.agent_ops_adapter._run", return_value={"data": {"executions": [
            {"issue": "arthexis/gway-wire#48", "state": "finished",
             "at": "2026-01-01T00:00:00Z", "artifact": "internal"},
            {"issue": "invalid", "state": "accepted", "at": "2026-01-01T00:00:00Z"},
        ]}}) as run:
            result = execute("agent-history", {"limit": 50})
        run.assert_called_once_with(["history", "--limit", "50"])
        self.assertEqual(result, {"data": {"executions": [
            {"issue": "arthexis/gway-wire#48", "state": "finished", "at": "2026-01-01T00:00:00Z"},
        ]}})

    def test_read_token_cannot_enumerate_history_but_can_read_issue_page(self):
        from gway_remote.api import handler_for
        credentials = Mock()
        credentials.verify.return_value = "read"
        handler_type = handler_for("operator-token", credentials)

        def request(command, token):
            body = json.dumps({"command": command, "arguments": {}}).encode()
            handler = handler_type.__new__(handler_type)
            handler.path = "/api/v1/execute"
            handler.headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                               "Content-Length": str(len(body))}
            handler.rfile = io.BytesIO(body)
            handler.respond = Mock()
            handler.do_POST()
            return handler.respond.call_args.args[0]

        with (patch("gway_remote.agent_ops_adapter.history", return_value={"data": {"executions": []}}) as history,
              patch("gway_remote.agent_ops_adapter.issues_page",
                    return_value={"data": {"issues": [], "next_cursor": None}}) as page):
            self.assertEqual(request("agent-history", "read-token"), 403)
            history.assert_not_called()
            self.assertEqual(request("agent-issues-page", "read-token"), 200)
            page.assert_called_once_with({})
            self.assertEqual(request("agent-history", "operator-token"), 200)
            history.assert_called_once_with({})
