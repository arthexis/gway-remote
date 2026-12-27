import unittest
from unittest.mock import patch
from gway_remote.mcp_bridge_gateway_dispatch import dispatch_node_tool, OPERATIONS

class GatewayDispatchTests(unittest.TestCase):
    def test_operation_catalog(self):
        self.assertEqual(OPERATIONS, {
            "node_list": ("inventory.list", "gway:read"),
            "node_file_upload": ("file.upload", "gway:execute"),
            "node_file_download": ("file.read", "gway:read"),
            "workspace_inspect": ("workspace.inspect", "gway:read"),
            "node_capabilities": ("inventory.capabilities", "gway:read"),
            "node_exec_preview": ("execution.preview", "gway:read"),
            "node_deploy_discovery": ("deployment.discovery", "gway:read"),
            "node_deploy_preview": ("deployment.preview", "gway:read"),
            "node_exec": ("execution.start", "gway:execute"),
            "node_result": ("execution.result", "gway:execute"),
            "node_cancel": ("execution.cancel", "gway:execute"),
            "node_deploy": ("deployment.start", "gway:execute"),
            "node_deploy_status": ("deployment.status", "gway:execute"),
        })

    def test_session_binding(self):
        with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix", return_value={"request_id": "b" * 32, "node": "gway-001", "status": "uncertain"}) as send:
            result = dispatch_node_tool(socket_path="/tmp/bridge.sock", key=b"k" * 32,
                session_id="a" * 48, audience="gway-001", principal="trusted",
                name="node_exec", arguments={"node": "gway-001", "command": "true", "request_id": "b" * 32})
            self.assertEqual(result["status"], "uncertain")
            self.assertTrue(send.call_args.kwargs["require_signed_reply"])
            self.assertEqual(send.call_args.kwargs["session_id"], "a" * 48)
            self.assertEqual(send.call_args.args[2]["operation"], "execution.start")

    def test_signed_execution_result_must_match_job_and_node(self):
        for result in ({"request_id": "c" * 32, "node": "gway-001"},
                       {"request_id": "b" * 32, "node": "gway-002"},
                       {"status": "uncertain"}):
            with self.subTest(result=result):
                with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix",
                           return_value=result):
                    with self.assertRaises(PermissionError):
                        dispatch_node_tool(socket_path="/tmp/bridge.sock",
                            key=b"k" * 32, session_id="a" * 48,
                            audience="gway-001", principal="trusted",
                            name="node_exec", arguments={"node": "gway-001",
                                "command": "true", "request_id": "b" * 32})

    def test_execution_reply_budgets_cover_bounded_ssh_calls(self):
        for name, args, timeout in (
            ("node_exec", {"node": "gway-001", "command": "true",
                           "request_id": "b" * 32, "wait_seconds": 10}, 45),
            ("node_exec", {"node": "gway-001", "command": "true",
                           "request_id": "b" * 32, "wait_seconds": 0}, 45),
            ("node_result", {"request_id": "b" * 32}, 20),
            ("node_cancel", {"request_id": "b" * 32}, 20),
            ("node_exec_preview", {"node": "gway-001", "command": "true"}, None),
        ):
            with self.subTest(name=name, args=args):
                with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix",
                           return_value={"request_id": "b" * 32,
                                         "node": "gway-001"}) as send:
                    dispatch_node_tool(socket_path="/unused", key=b"k" * 32,
                        session_id="a" * 48, audience="gway-001",
                        principal="trusted", name=name, arguments=args)
                    self.assertEqual(send.call_args.kwargs.get("timeout"), timeout)
                    self.assertEqual(send.call_args.args[2]["expires_at"]
                                     - send.call_args.args[2]["issued_at"], 30)
                    if timeout is not None:
                        self.assertTrue(send.call_args.kwargs["require_signed_reply"])

    def test_lost_execution_reply_is_not_replayed(self):
        with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix",
                   side_effect=TimeoutError("reply timed out")) as send:
            with self.assertRaises(TimeoutError):
                dispatch_node_tool(socket_path="/unused", key=b"k" * 32,
                    session_id="a" * 48, audience="gway-001",
                    principal="trusted", name="node_exec",
                    arguments={"node": "gway-001", "command": "true",
                               "request_id": "b" * 32})
            send.assert_called_once()

    def test_wrong_node_rejected(self):
        with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix") as send:
            with self.assertRaises(PermissionError):
                dispatch_node_tool(socket_path="/tmp/bridge.sock", key=b"k" * 32,
                    session_id="a" * 48, audience="gway-001", principal="trusted",
                    name="node_deploy", arguments={"node": "gway-002"})
            send.assert_not_called()

if __name__ == "__main__":
    unittest.main()
