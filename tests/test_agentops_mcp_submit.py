"""AgentOps submit is provider-owned; the legacy static route is retired."""
import json
import unittest
from unittest.mock import patch
from gway_remote import mcp_agent, mcp_bearer_gateway
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.mcp_tool_scope import required_scope

SUBMIT = {"name": "submit", "description": "Request a frozen issue",
          "inputSchema": {"type": "object", "properties": {
              "ref": {"type": "string"}, "at": {"type": "string"}},
              "required": ["ref", "at"], "additionalProperties": False},
          "annotations": {"readOnlyHint": False}}
ARGS = {"ref": "arthexis/gway-bastion#8", "at": "2026-11-05T20:00:00.000000Z"}


class AgentSubmitMcpTests(unittest.TestCase):
    def setUp(self):
        self.registration = SourceRegistration(source_id="agentops", revision="a"*40,
            executable="/usr/bin/python3", argv=("/usr/bin/python3", "-m", "gway_agent_ops.mcp_stdio"),
            run_as="agent", enabled=True)
        for attr, value in (("_SOURCE_REGISTRATIONS", (self.registration,)),
                            ("_SOURCE_APPROVED", {"agentops": ()})):
            patcher = patch.object(mcp_agent, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        discover = patch.object(mcp_agent, "list_source_tools", return_value=[SUBMIT])
        discover.start()
        self.addCleanup(discover.stop)

    def test_submit_is_discovered_and_not_read_only(self):
        tools = {tool["name"]: tool for tool in mcp_agent.list_tools()}
        self.assertNotIn("agent_submit", tools)
        submit = tools["agentops__submit"]
        self.assertEqual(required_scope(submit), "execute")
        self.assertEqual(set(submit["inputSchema"]["required"]), {"ref", "at"})

    def test_submit_preserves_provider_and_frozen_identity(self):
        with patch.object(mcp_agent, "call_source_tool", return_value={"status": "ok"}) as call:
            self.assertEqual(mcp_agent.call_tool("agentops__submit", ARGS, authorized_scope="execute"),
                             {"status": "ok"})
        call.assert_called_once_with(self.registration, "submit", ARGS, SUBMIT,
                                     authorized_scope="execute")

    def test_resubmission_forwards_fresh_provider_result_during_publication(self):
        import tempfile
        from pathlib import Path
        from gway_remote.best_effort import component_publication
        results = [{"state": "discarded"}, {"state": "awaiting_dispatch", "at": "provider-time"}]
        with tempfile.TemporaryDirectory() as directory, patch(
                "gway_remote.best_effort.DEFAULT_DIR", Path(directory)), patch.object(
                mcp_agent, "call_source_tool", side_effect=results) as call:
            with component_publication(Path(directory), "gway-agent-ops"):
                for expected in results:
                    self.assertEqual(mcp_agent.call_tool("agentops__submit", dict(ARGS),
                                                         authorized_scope="execute"), expected)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0], call.call_args_list[1])

    def test_read_scope_and_legacy_name_never_dispatch(self):
        with patch.object(mcp_agent, "call_source_tool") as call:
            with self.assertRaisesRegex(ValueError, "mcp_execute_scope_required"):
                mcp_agent.call_tool("agentops__submit", ARGS)
            with self.assertRaisesRegex(ValueError, "mcp_tool_not_allowed"):
                mcp_agent.call_tool("agent_submit", ARGS, authorized_scope="execute")
        call.assert_not_called()

    def test_gateway_admits_only_namespaced_route_syntax(self):
        def payload(name):
            return json.dumps({"jsonrpc": "2.0", "method": "tools/call",
                               "params": {"name": name, "arguments": ARGS}})
        self.assertFalse(mcp_bearer_gateway.inspect_rpc(payload("agent_submit")))
        self.assertTrue(mcp_bearer_gateway.inspect_rpc(payload("agentops__submit")))
