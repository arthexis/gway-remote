"""Known read errors preserve failure semantics without relaxing admission."""
import json
import subprocess
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gway_remote.mcp_gateway_federation import federated_tool_result
from gway_remote.mcp_node_providers import provider_call, NodeProviderError
from gway_remote.mcp_provider_transport import ProviderTransport, ProviderUnavailable, ProviderSSHExit
from gway_remote.mcp_source_stdio import ProviderResponseError
from tests.test_mcp_node_providers import REG, READ, WRITE


class ClassifiedReadErrors(unittest.TestCase):
    def read(self, code, tool=READ["name"], authorized_scope="read"):
        reg = replace(REG, source_id="repo")
        with (patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r),
              patch("gway_remote.mcp_source_stdio._Session") as factory):
            session = MagicMock()
            session.request.side_effect = [{"tools": [READ, WRITE]}, ProviderResponseError(code)]
            factory.return_value.__enter__.return_value = session
            try:
                return provider_call([reg], provider="repo", tool=tool, arguments={},
                                     authorized_scope=authorized_scope)
            finally:
                self.assertLessEqual(session.request.call_count, 2)

    def test_read_error_is_not_reported_as_success_at_gateway(self):
        for code, expected in ((-32602, "provider_invalid_arguments"), (-32000, "provider_execution_failed")):
            with self.subTest(code=code):
                provider = self.read(code)
                self.assertIs(provider["isError"], True)
                detail = json.loads(provider["content"][0]["text"])
                self.assertEqual(detail, {"error": expected, "retryable": False})
                projected = federated_tool_result(provider, provider="repo")
                self.assertIs(projected["isError"], True)
                self.assertEqual(json.loads(projected["content"][0]["text"]), provider)

    def test_execute_and_permission_failure_are_not_reclassified(self):
        with self.assertRaisesRegex(NodeProviderError, "provider_execution_failed"):
            self.read(-32000, tool=WRITE["name"], authorized_scope="execute")
        with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
            self.read(-32602, tool=WRITE["name"], authorized_scope="read")

    def test_read_outage_requires_matching_exact_envelope(self):
        transport = ProviderTransport(object())
        request = {"operation": "provider_read", "provider": "repo", "tool": "symbols", "arguments": {}}
        for changes, error_type in (
            ({}, ProviderUnavailable),
            ({"request_id": "0" * 32}, ValueError),
            ({"node": "gway-002"}, ValueError),
            ({"error": "permission_denied"}, ValueError),
            ({"extra": "unsolicited"}, ValueError),
        ):
            with self.subTest(changes=changes):
                sent = []
                def send(payload):
                    sent.append(payload)
                    return {"node": "gway-001", "request_id": payload["request_id"],
                            "error": "provider_unavailable", **changes}
                with (patch("gway_remote.mcp_provider_transport.pinned_transport",
                            return_value=SimpleNamespace(invoke=send)),
                      self.assertRaises(error_type)):
                    transport.invoke("gway-001", request, trusted_scope="read")
                self.assertEqual(len(sent), 1)

    def test_bare_ssh_failure_still_denied(self):
        def send(payload):
            raise subprocess.CalledProcessError(255, ["private-command"], stderr=b"private")
        request = {"operation": "provider_read", "provider": "repo", "tool": "symbols", "arguments": {}}
        with (patch("gway_remote.mcp_provider_transport.pinned_transport",
                    return_value=SimpleNamespace(invoke=send)),
              self.assertRaises(ProviderSSHExit)):
            ProviderTransport(object()).invoke("gway-001", request, trusted_scope="read")
