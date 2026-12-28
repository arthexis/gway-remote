"""Exercise the authenticated MCP entry point without an actual node."""
import io
import json
import unittest
from contextlib import nullcontext
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gway_remote.mcp_bearer_gateway import Handler
from gway_remote.mcp_gateway_catalog import EXEC_TOOLS


class GatewayRequestIDTests(unittest.TestCase):
    def call(self, name, request_id):
        args = {"node": "gway-002", "command": "true", "request_id": request_id}
        data = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                           "params": {"name": name, "arguments": args}}).encode()
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(execution=self.execution, bridge_sessions=object(),
                                         bridge_transport=("test.sock", b"test"),
                                         registry=Mock())
        handler.server.registry.execution_principal.return_value = "test-operator"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(data))
        handler.rfile, handler.wfile = io.BytesIO(data), io.BytesIO()
        handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
        handler._process_authenticated("test", True, True)
        handler.send_response.assert_called_once_with(200)
        reply = json.loads(handler.wfile.getvalue())
        self.assertEqual(reply["id"], 9)
        return reply["result"]

    def setUp(self):
        self.execution = Mock()
        self.session = self.enterContext(patch(
            "gway_remote.mcp_bridge_gateway_session.gateway_bridge_session",
            return_value=nullcontext("test-session")))
        self.transport = self.enterContext(patch(
            "gway_remote.mcp_bridge_gateway_dispatch.call_unix"))

    def test_invalid_ids_are_rejected_before_bridge_or_ledger(self):
        for tool in ("node_exec", "node_result", "node_cancel", "node_exec_diagnostic",
                     "node_deploy", "node_deploy_status", "node_file_upload"):
            for rid in ("a" * 31, "a" * 33, "g" * 32, "A" * 32, "a" * 32 + "\n", None):
                with self.subTest(tool=tool, rid=rid):
                    result = self.call(tool, rid)
                    self.assertTrue(result["isError"])
                    detail = json.loads(result["content"][0]["text"])
                    self.assertEqual(detail["code"], "invalid_request_id")
                    self.assertFalse(detail["dispatched"])
                    self.assertNotIn("outcome_unknown", json.dumps(result))
        self.session.assert_not_called()
        self.transport.assert_not_called()
        self.assertEqual(self.execution.mock_calls, [])

    def test_valid_id_keeps_caller_identity_and_uncertainty_does_not_replay(self):
        rid = "0123456789abcdef" * 2
        self.transport.return_value = {"node": "gway-002", "request_id": rid, "status": "accepted"}
        result = self.call("node_exec", rid)
        self.assertEqual(json.loads(result["content"][0]["text"])["request_id"], rid)
        self.transport.assert_called_once()
        self.assertEqual(self.transport.call_args.args[2]["arguments"]["request_id"], rid)
        self.transport.reset_mock()
        self.transport.side_effect = TimeoutError
        result = self.call("node_exec", rid)
        self.assertTrue(result["isError"])
        self.assertEqual(result["_meta"]["gway/recovery"]["reason"], "outcome_unknown")
        self.transport.assert_called_once()

    def test_exec_catalog_describes_generation_and_exact_length(self):
        tools = {entry["name"]: entry for entry in EXEC_TOOLS}
        for name in ("node_exec", "node_deploy", "node_deploy_status", "node_result",
                     "node_cancel", "node_exec_diagnostic"):
            prop = tools[name]["inputSchema"]["properties"]["request_id"]
            self.assertEqual((prop["minLength"], prop["maxLength"]), (32, 32))
            self.assertEqual(prop["pattern"], "^[0-9a-f]{32}$")
        self.assertIn("secrets.token_hex(16)", tools["node_exec"]["inputSchema"]
                      ["properties"]["request_id"]["description"])
