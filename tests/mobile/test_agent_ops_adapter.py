import unittest
from unittest.mock import patch, Mock
from gway_remote import agent_ops_adapter
from gway_remote.mobile import commands, execute


class AgentOpsAdapterTests(unittest.TestCase):
    def test_read_only_mobile_operations_are_advertised(self):
        advertised = {item["name"]: item for item in commands()}
        for name in ("agent-issues", "agent-status"):
            self.assertTrue(advertised[name]["read_only"])
            self.assertEqual(advertised[name]["arguments"], {})

    def test_invalid_arguments_never_execute(self):
        for name in ("agent-issues", "agent-status"):
            with self.subTest(name=name), patch.object(agent_ops_adapter, "_run") as runner:
                with self.assertRaisesRegex(ValueError, "invalid_arguments"):
                    execute(name, {"extra": "value"})
                runner.assert_not_called()

    @patch.object(agent_ops_adapter, "_agent_path", return_value="/usr/local/bin/agent")
    @patch.object(agent_ops_adapter.subprocess, "run")
    def test_exact_argv_no_shell(self, run, _path):
        run.return_value = Mock(returncode=0, stdout='{"schema_version":1,"command":"issues","status":"ok","data":{"issues":[]},"error":null}')
        self.assertEqual(execute("agent-issues", {})["data"], {"issues": []})
        self.assertEqual(run.call_args.args[0], ["/usr/local/bin/agent", "issues", "--json"])
        self.assertEqual(run.call_args.kwargs["timeout"], 20)
        self.assertFalse(run.call_args.kwargs["check"])
        from gway_remote.target_export import export_targets
        expected = ",".join(t["repository"] for t in export_targets()["targets"])
        self.assertIn("arthexis/gway-bastion", expected)
        self.assertEqual(run.call_args.kwargs["env"]["GWAY_AGENT_ALLOWED_REPOS"], expected)


    @patch.object(agent_ops_adapter, "_agent_path", return_value="/usr/local/bin/agent")
    @patch.object(agent_ops_adapter.subprocess, "run")
    def test_issue_submission_and_preview_inherit_repository_allowlist(self, run, _path):
        from gway_remote.target_export import export_targets
        expected = ",".join(row["repository"] for row in export_targets()["targets"])
        for command, argv in (
            ("submit", ["submit", "arthexis/gway-bastion#2", "--at", "2026-10-21T03:00:00Z"]),
            ("preview", ["preview", "arthexis/gway-bastion#2"]),
        ):
            with self.subTest(command=command):
                run.return_value = Mock(returncode=0, stdout=(
                    '{"schema_version":1,"command":"' + command +
                    '","status":"ok","data":{"state":"requested"},"error":null}'))
                agent_ops_adapter._run(argv)
                self.assertEqual(run.call_args.kwargs["env"]["GWAY_AGENT_ALLOWED_REPOS"], expected)
                self.assertIn("arthexis/gway-bastion", expected)

    @patch.object(agent_ops_adapter, "_agent_path", return_value="/usr/local/bin/agent")
    @patch.object(agent_ops_adapter.subprocess, "run")
    def test_invalid_json_is_an_error(self, run, _path):
        run.return_value = Mock(returncode=0, stdout="not-json")
        with self.assertRaisesRegex(RuntimeError, "agent_invalid_json"):
            execute("agent-status", {})



class AgentStatusQuotaContract(unittest.TestCase):
    @patch.object(agent_ops_adapter, "_agent_path", return_value="/fixture/agent")
    @patch.object(agent_ops_adapter.subprocess, "run")
    def test_mobile_preserves_plan_windows_and_informational_wle(self, run, _path):
        import json
        for plan in ("plus", "pro", "prolite"):
            with self.subTest(plan=plan):
                both = plan == "plus"
                window = dict(plan=plan, applicable=True, available=True,
                              source="codex_app_server_rate_limits",
                              observed_at="2026-12-04T17:00:00Z",
                              resets_at="2026-12-04T20:00:00Z", remaining_percent=50)
                short = window if both else dict(plan=plan, applicable=False, available=False,
                                                 resets_at=None, remaining_percent=None)
                envelope = dict(schema_version=1, command="status", status="ok", error=None,
                    data=dict(quota=dict(plan=plan, informational=True,
                              applicable_windows=["five_hour", "weekly"] if both else ["weekly"]),
                              budget=dict(five_hour=short, weekly=window),
                              budget_pacing=dict(weekly=dict(actual_used_percent=50,
                                  working_linear_expected_used_percent=6.14))))
                run.return_value = Mock(returncode=0, stdout=json.dumps(envelope))
                response = execute("agent-status", {})
                self.assertEqual(response["data"], envelope["data"])
                self.assertEqual(run.call_args.args[0], ["/fixture/agent", "status", "--json"])
        self.assertEqual(run.call_count, 3)


if __name__ == "__main__":
    unittest.main()
