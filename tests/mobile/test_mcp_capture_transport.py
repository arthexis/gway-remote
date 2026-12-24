"""Exercise the pinned SSH response boundary without a live device."""
import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from gway_remote.mcp_bearer_gateway import _federated_rejection_context
from gway_remote.mcp_gateway_federation import federated_tool_result
from gway_remote.mcp_provider_delivery import (
    MAX_CAPTURE_REPLY_BYTES, MAX_REPLY_BYTES, NodeReplyTooLarge,
)
from gway_remote.watchtower_exec_transport import SSHTransport


class CaptureTransportTests(unittest.TestCase):
    def setUp(self):
        self.node = SimpleNamespace(
            node="gway-001", wireguard_address="10.0.0.1", remote_user="tester",
            known_hosts="/unused", identity_file="/unused", ssh_host_alias="test",
            host_key_sha256="a" * 64,
        )
        self.request = dict(node=self.node.node, request_id="a" * 32,
                            operation="provider_call", provider="webos",
                            tool="capture", arguments={})
        self.runner = Mock()
        self.transport = SSHTransport(self.node, run=self.runner)

    def image(self, size):
        data = base64.b64encode(b"\xff\xd8" + bytes(size - 2)).decode()
        return {"content": [{"type": "image", "mimeType": "image/jpeg", "data": data}]}

    def wire(self, result, **changes):
        row = dict(node=self.node.node, request_id=self.request["request_id"], result=result)
        row.update(changes)
        return json.dumps(row).encode() + b"\n"

    def invoke(self, wire, **changes):
        self.runner.return_value.stdout = wire
        return self.transport.invoke({**self.request, **changes})["result"]

    def test_maximum_jpeg_survives_one_call(self):
        image = self.image(140_000)
        wire = self.wire(image)
        self.assertGreater(len(wire), MAX_REPLY_BYTES)
        result = self.invoke(wire)
        self.assertEqual(federated_tool_result(result, provider="webos"), image)
        self.runner.assert_called_once()

    def test_only_capture_can_cross_normal_limit(self):
        wire = self.wire(self.image(140_000))
        for change in ({"tool": "read"}, {"provider": "unknown"}):
            with self.assertRaises(NodeReplyTooLarge):
                self.invoke(wire, **change)
        small = self.wire({"content": []})
        self.invoke(small.ljust(MAX_REPLY_BYTES), tool="read")
        with self.assertRaises(NodeReplyTooLarge):
            self.invoke(small.ljust(MAX_REPLY_BYTES + 1), tool="read")

    def test_large_response_still_requires_identity_and_valid_image(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            self.invoke(self.wire(self.image(140_000), request_id="b" * 32))
        for result in (self.image(140_001), {"content": [{"type": "text", "text": "x" * 135000}]}):
            with self.assertRaisesRegex(ValueError, "invalid_provider_image"):
                self.invoke(self.wire(result))

    def test_wire_limit_and_redacted_diagnostics(self):
        wire = self.wire(self.image(140_000)).ljust(MAX_CAPTURE_REPLY_BYTES)
        self.invoke(wire)
        with self.assertRaises(NodeReplyTooLarge) as caught:
            self.invoke(wire + b"!")
        context = _federated_rejection_context("forwarding", "webos__capture", caught.exception)
        self.assertEqual(context, dict(stage="forwarding", operation="other",
                                      detail="node_reply_too_large", reply_bytes=len(wire) + 1,
                                      limit_bytes=len(wire)))
        context = _federated_rejection_context("forwarding", "webos__capture", ValueError("private"))
        self.assertEqual(context["detail"], "value_error")
