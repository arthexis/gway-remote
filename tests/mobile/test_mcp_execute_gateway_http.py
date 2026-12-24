"""End-to-end HTTP authorization boundary, with no real remote SSH execution."""
from pathlib import Path
import json
import tempfile
import threading
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tests.helpers.mcp_http import mcp_call, bearer_post
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import make_server


class GatewayExecuteHTTPTests(unittest.TestCase):
    def test_only_execute_scope_can_dispatch_without_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "credentials.db")
            read_token = registry.issue(scope="gway:feed-publish", operator_approved=True)
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute_token = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            mock_execution = Mock()
            mock_execution.exec.return_value = {
                "node": "gway-001", "request_id": "a"*32, "status": "dispatched"}
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:19011/mcp", "backend-secret",
                             execution=mock_execution) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    body = mcp_call('node_exec', {'node': 'gway-001',
                        'command': 'uptime', 'request_id': 'a' * 32})
                    def call(token):
                        request = bearer_post(endpoint, body, token)
                        try:
                            with urlopen(request, timeout=3) as response:
                                return response.status, json.loads(response.read())
                        except HTTPError as exc:
                            code = exc.code
                            exc.close()
                            return code, None
                    denied_status, denied = call(read_token)
                    self.assertEqual(denied_status, 401)
                    self.assertIsNone(denied)
                    mock_execution.exec.assert_not_called()
                    code, result = call(execute_token)
                    self.assertEqual(code, 200)
                    self.assertEqual(result["result"]["content"][0]["type"], "text")
                    mock_execution.exec.assert_called_once_with(
                        principal=parent.split("_", 2)[1],
                        node="gway-001", command="uptime", request_id="a"*32)
                    mock_execution.exec.return_value = {
                        "node": "gway-001", "request_id": "a"*32, "status": "uncertain",
                        "failure_stage": "ssh_transport"}
                    mock_execution.ledger = None
                    receipt = call(execute_token)[1]["result"]
                    self.assertNotIn("recovery", json.loads(receipt["content"][0]["text"]))
                    recovered = receipt["_meta"]["gway/recovery"]
                    self.assertEqual(recovered["reason"], "ssh_transport")
                    self.assertIsNone(recovered["dispatched"])
                    mock_execution.exec.side_effect = PermissionError("private detail")
                    rejected = call(execute_token)[1]["result"]
                    self.assertNotIn("private detail", json.dumps(rejected))
                    self.assertFalse(rejected["_meta"]["gway/recovery"]["retryable"])
                    self.assertTrue(registry.revoke(parent.split("_", 2)[1]))
                    self.assertEqual(call(execute_token)[0], 401)
                finally:
                    gateway.shutdown()
                    thread.join()



class GatewayFederationRoutesHTTPTests(unittest.TestCase):
    def test_public_oauth_and_one_federated_discovery_per_call(self):
        """Loopback only: no SSH, remote provider, or real deployment."""
        from gway_remote.mcp_gateway_federation import FederatedProviders
        from tests.helpers.mcp_provider import provider_reply
        from tests.helpers.mcp_federation import fixture_tool

        class LocalTransport:
            def __init__(self):
                self.calls = []

            def invoke(self, node, request, *, trusted_scope):
                self.calls.append((node, dict(request), trusted_scope))
                if request["operation"] == "provider_list":
                    response = provider_reply(
                        node, tools=[fixture_tool("lookup", read=True),
                                     fixture_tool("update")])
                    response["providers"][0]["supports_provider_read"] = True
                    return response
                if request["operation"] in ("provider_call", "provider_read"):
                    return {"content": []}
                raise AssertionError("Unexpected operation")

        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read_token = registry.issue()
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute_token = registry.issue(
                scope="gway:execute", parent_id=parent.split("_", 2)[1])
            transport = LocalTransport()
            federation = FederatedProviders(
                transport=transport, nodes=lambda: ("gway-001",))
            with make_server(
                ("127.0.0.1", 0), BearerVerifier(registry.path),
                "http://127.0.0.1:19011/mcp", "backend-secret",
                federation=federation,
            ) as gateway:
                thread = threading.Thread(target=gateway.serve_forever,
                                          daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port

                    def call(name, token):
                        request = bearer_post(endpoint, mcp_call(name), token)
                        try:
                            with urlopen(request, timeout=3) as response:
                                return response.status
                        except HTTPError as exc:
                            status = exc.code
                            exc.close()
                            return status

                    self.assertEqual(call("odoo__lookup", None), 401)
                    self.assertEqual(len(transport.calls), 0)

                    self.assertEqual(call("odoo__lookup", read_token), 200)
                    self.assertEqual(
                        [x[1]["operation"] for x in transport.calls],
                        ["provider_list", "provider_call"])
                    self.assertEqual(transport.calls[-1][2], "execute")

                    self.assertEqual(call("odoo__update", read_token), 200)
                    self.assertEqual(
                        [x[1]["operation"] for x in transport.calls],
                        ["provider_list", "provider_call", "provider_list", "provider_call"])

                    self.assertEqual(call("odoo__update", execute_token), 200)
                    self.assertEqual(
                        [x[1]["operation"] for x in transport.calls],
                        ["provider_list", "provider_call", "provider_list", "provider_call",
                         "provider_list", "provider_call"])
                    self.assertEqual(transport.calls[-1][2], "execute")

                    self.assertEqual(call("odoo__missing", execute_token), 403)
                    self.assertEqual(transport.calls[-1][1]["operation"],
                                     "provider_list")
                finally:
                    gateway.shutdown()
                    thread.join()


    def test_receiver_capability_preserves_public_read_write_boundary(self):
        """Current node advertises provider_read; no live SSH or provider."""
        from gway_remote.mcp_gateway_federation import FederatedProviders
        from tests.helpers.mcp_provider import provider_reply
        from tests.helpers.mcp_federation import fixture_tool

        class CompatibleNode:
            def __init__(self):
                self.calls = []

            def invoke(self, node, request, *, trusted_scope):
                self.calls.append((request["operation"], trusted_scope))
                if request["operation"] == "provider_list":
                    reply = provider_reply(
                        node, tools=[fixture_tool("lookup", read=True),
                                     fixture_tool("update")])
                    reply["providers"][0]["supports_provider_read"] = True
                    return reply
                if request["operation"] in ("provider_read", "provider_call"):
                    return {"content": []}
                raise AssertionError("unexpected node operation")

        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read_token = registry.issue()
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute_token = registry.issue(
                scope="gway:execute", parent_id=parent.split("_", 2)[1])
            node = CompatibleNode()
            federation = FederatedProviders(
                transport=node, nodes=lambda: ("gway-001",))
            with make_server(
                ("127.0.0.1", 0), BearerVerifier(registry.path),
                "http://127.0.0.1:19011/mcp", "backend-secret",
                federation=federation,
            ) as gateway:
                thread = threading.Thread(target=gateway.serve_forever,
                                          daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port

                    def status(name, token):
                        request = bearer_post(endpoint, mcp_call(name), token)
                        try:
                            with urlopen(request, timeout=3) as response:
                                return response.status
                        except HTTPError as exc:
                            code = exc.code
                            exc.close()
                            return code

                    self.assertEqual(status("odoo__lookup", read_token), 200)
                    self.assertEqual(node.calls,
                                     [("provider_list", "read"),
                                      ("provider_call", "execute")])

                    self.assertEqual(status("odoo__update", read_token), 200)
                    self.assertEqual(node.calls[-1], ("provider_call", "execute"))
                    self.assertEqual(len(node.calls), 4)

                    self.assertEqual(status("odoo__update", execute_token), 200)
                    self.assertEqual(node.calls[-2:],
                                     [("provider_list", "read"),
                                      ("provider_call", "execute")])
                finally:
                    gateway.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
