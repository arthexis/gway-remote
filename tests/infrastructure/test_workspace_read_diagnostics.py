"""Offline regression tests for read-only MCP diagnostics and receipt boundaries."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote.mcp_workspace_inspect import WorkspaceUnavailable, inspect_authorized
from gway_remote.mcp_bridge_transport import BridgeReadUnavailable, call_unix
from gway_remote.mcp_bridge_gateway_dispatch import dispatch_node_tool


class WorkspaceReadDiagnosticsTests(unittest.TestCase):
    def test_tampered_hmac_read_reply_rejected(self):
        """A forged signed-looking diagnostic must not cross the bridge."""
        from unittest.mock import MagicMock
        fake_socket = MagicMock()
        fake_socket.__enter__.return_value = fake_socket
        fake_stream = MagicMock()
        fake_stream.__enter__.return_value = fake_stream
        fake_stream.readline.return_value = (
            json.dumps({"ok": False, "error": "read_unavailable",
                        "code": "workspace_not_configured",
                        "reply_signature": "0" * 64}).encode() + b"\n"
        )
        fake_socket.makefile.return_value = fake_stream
        with patch("gway_remote.mcp_bridge_transport.socket.socket",
                   return_value=fake_socket):
            with self.assertRaisesRegex(PermissionError, "unauthenticated bridge response"):
                call_unix("/private/socket", b"x" * 32,
                          {"version": 1, "operation": "workspace.inspect"},
                          session_id="a" * 48, require_signed_reply=True)

    def test_bridge_codes_are_allowlisted(self):
        self.assertEqual(BridgeReadUnavailable("workspace_not_configured").code,
                         "workspace_not_configured")
        with self.assertRaises(ValueError):
            BridgeReadUnavailable("/private/secret/path")

    def test_bridge_read_reply_must_be_authenticated(self):
        with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix",
                   return_value={"state": "unknown"}) as call:
            dispatch_node_tool(
                socket_path="/private/socket", key=b"x" * 32,
                session_id="a" * 48, audience="gway-001", principal="test",
                name="workspace_inspect",
                arguments={"node": "gway-001", "repository": "arthexis/ocpp-reports"})
            self.assertTrue(call.call_args.kwargs["require_signed_reply"])
            dispatch_node_tool(
                socket_path="/private/socket", key=b"x" * 32,
                session_id="a" * 48, audience="gway-001", principal="test",
                name="node_deploy_preview",
                arguments={"node": "gway-001", "application": "ocpp-reports"})
            self.assertTrue(call.call_args.kwargs["require_signed_reply"])

    def test_cross_node_bridge_rejected_before_dispatch(self):
        with patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix") as call:
            with self.assertRaises(PermissionError):
                dispatch_node_tool(
                    socket_path="/private/socket", key=b"x" * 32,
                    session_id="a" * 48, audience="gway-001", principal="test",
                    name="workspace_inspect",
                    arguments={"node": "gway-002", "repository": "arthexis/ocpp-reports"})
            call.assert_not_called()

    def inspect(self, *, node="gway-001", receipt=None, registered=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            providers = []
            if registered:
                subprocess.run(["git", "init", "-q", str(root)], check=True)
                subprocess.run(["git", "-C", str(root), "remote", "add", "origin",
                                "https://github.com/arthexis/ocpp-reports.git"], check=True)
                providers.append(SimpleNamespace(enabled=True, deployment={"checkout": str(root)}))
            with patch("gway_remote.mcp_workspace_inspect.validate_deployment",
                       side_effect=lambda record: record):
                return inspect_authorized(
                    {"node": node, "repository": "arthexis/ocpp-reports"},
                    trusted_node="gway-001", registry=root, trusted_uid=root.stat().st_uid,
                    discover=lambda: providers, deployment_receipt=receipt)

    def test_unconfigured_and_wrong_node_have_safe_codes(self):
        with self.assertRaises(WorkspaceUnavailable) as cm:
            self.inspect(node="gway-002")
        self.assertEqual(cm.exception.code, "node_binding_mismatch")
        result = self.inspect()
        for field in ("head", "branch", "clean_tracked"):
            self.assertEqual(result["git"][field], {
                "state": "unknown", "reason": "repository_not_registered", "value": None})

    def test_registration_and_missing_receipt_fail_closed(self):
        result = self.inspect(registered=True)
        self.assertEqual(result["git"]["branch"]["state"], "observed")
        self.assertEqual(result["deployment"], {
            "state": "unknown", "reason": "deployment evidence not supplied"})

    def test_unverified_receipt_cannot_claim_activation(self):
        receipt = {"repository": "arthexis/ocpp-reports", "installation_state": "activated",
                   "activated_revision": "a" * 40, "runtime_state": "healthy", "evidence": []}
        result = self.inspect(registered=True, receipt=receipt)
        self.assertEqual(result["deployment"]["reason"], "no verified active release")
        receipt["evidence"] = ["verified_active_release"]
        self.assertEqual(self.inspect(receipt=receipt)["deployment"]["state"], "unknown")
        verified = self.inspect(registered=True, receipt=receipt)
        self.assertEqual(verified["deployment"]["installed_sha"], "a" * 40)
        self.assertEqual(verified["deployment"]["runtime_state"], "healthy")


if __name__ == "__main__":
    unittest.main()
