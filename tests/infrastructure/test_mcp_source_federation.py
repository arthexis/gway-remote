import unittest
from unittest.mock import patch

from gway_remote import mcp_agent
from gway_remote.mcp_bearer_gateway import inspect_rpc, make_server
from gway_remote.mcp_source_registry import SourceRegistration

TOOL = {"name": "ping", "description": "Read status",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True}}


class FederationIntegrationTests(unittest.TestCase):
    def tearDown(self):
        mcp_agent.configure_sources((), {})

    def test_default_is_unchanged(self):
        self.assertNotIn("odoo__ping", [t["name"] for t in mcp_agent.list_tools()])
        with self.assertRaises(ValueError):
            mcp_agent.call_tool("odoo__ping", {})

    def test_backend_namespaces_and_dispatches_approved_source(self):
        registration = SourceRegistration(
            source_id="odoo", revision="a" * 40, executable="/opt/odoo/bin/mcp",
            argv=("/opt/odoo/bin/mcp",), run_as="odoomcp", enabled=True)
        mcp_agent.configure_sources((registration,), {"odoo": (TOOL,)})
        self.enterContext(patch.object(mcp_agent, "list_source_tools", return_value=[TOOL]))
        self.assertIn("odoo__ping", [t["name"] for t in mcp_agent.list_tools()])
        with patch.object(mcp_agent, "call_source_tool", return_value={"content": []}) as call:
            self.assertEqual(mcp_agent.call_tool("odoo__ping", {}), {"content": []})
            self.assertEqual(call.call_args.args[1], "ping")
        with self.assertRaises(ValueError):
            mcp_agent.call_tool("odoo__unknown", {})

    def test_gateway_does_not_trust_advertised_names_by_default(self):
        import json
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "odoo__ping", "arguments": {}}}).encode()
        # RPC syntax acceptance cannot grant a route or permission.
        self.assertTrue(inspect_rpc(payload))
        with patch.object(mcp_agent, "call_source_tool") as invoke:
            with self.assertRaisesRegex(ValueError, "mcp_tool_not_allowed"):
                mcp_agent.call_tool("odoo__ping", {})
            invoke.assert_not_called()
        self.assertFalse(inspect_rpc(payload.replace(b"odoo__ping", b"bad/name")))

    @patch("gway_remote.mcp_bearer_gateway.GatewayServer")
    def test_startup_still_validates_catalog_without_granting_routes(self, server):
        def start(tool):
            return make_server(("127.0.0.1", 0), None, "http://127.0.0.1:8080/mcp",
                               "fixture", approved_sources={"odoo__ping": tool})

        valid = {**TOOL, "name": "odoo__ping"}
        self.assertIs(start(valid), server.return_value)
        self.assertNotIn("approved_sources", vars(server.return_value))
        with self.assertRaisesRegex(ValueError, "mcp_tool_not_allowed"):
            mcp_agent.call_tool("odoo__ping", {})
        for invalid in (TOOL, {**valid, "annotations": {"readOnlyHint": False}},
                        {**valid, "annotations": {"readOnlyHint": True, "destructiveHint": True}}):
            with self.subTest(tool=invalid), self.assertRaisesRegex(ValueError, "invalid approved source"):
                start(invalid)


if __name__ == "__main__":
    unittest.main()
