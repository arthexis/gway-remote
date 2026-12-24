"""Correlate private phase timing for the approved 001 read, not public output."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote.android_path_timing import paired_status_phases
from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_protocol import serve_one

NODE = "gway-001"
REG = SourceRegistration(source_id="agentops", revision="a" * 40,
                         executable="/usr/bin/python3", argv=("/usr/bin/python3",),
                         run_as="arthe", enabled=True)
RPC = {"operation": "provider_read", "provider": "agentops", "tool": "status",
       "arguments": {}}
RESULT = {"content": [{"type": "text", "text": '{"active":false}'}]}


class Session:
    def __init__(self, *_a, **_kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        pass

    def initialize(self):
        pass

    def request(self, _rid, method, _params):
        if method == "tools/list":
            return {"tools": [{"name": "status", "description": "Read status",
                               "inputSchema": {"type": "object"},
                               "annotations": {"readOnlyHint": True}}]}
        if method == "tools/call":
            return RESULT
        raise AssertionError(method)


class StatusTimingTests(unittest.TestCase):
    def test_real_node_dispatch_pairs_only_matching_read_and_keeps_result_unchanged(self):
        observed = {}

        class Transport:
            node = SimpleNamespace(node=NODE)

            def invoke(self, payload):
                observed["wire"] = json.dumps(payload).encode()
                reply = serve_one(observed["wire"], hostname=NODE)
                observed["reply"] = reply
                return reply

        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                    return_value=[REG]),
              patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r),
              patch("gway_remote.mcp_source_stdio._Session", Session)):
            self.assertEqual(ProviderTransport(Transport()).invoke(
                NODE, RPC, trusted_scope="read"), RESULT)
        self.assertNotIn("agentops_status_timing", RESULT)
        req, reply = observed["wire"], observed["reply"]
        self.assertEqual(reply["result"], RESULT)
        phases = paired_status_phases(req, json.dumps(reply), 1000)
        self.assertIsNotNone(phases)
        self.assertEqual(phases["outside_node_protocol_ms"], 1000 - phases["node_protocol_ms"])
        for change in ({"request_id": "9" * 32}, {"node": "gway-002"},
                       {"agentops_status_timing": {}},
                       {"agentops_status_timing": {**reply["agentops_status_timing"],
                                                  "provider_list_ms": True}}):
            with self.subTest(change=change):
                self.assertIsNone(paired_status_phases(req, json.dumps({**reply, **change}), 1000))
        self.assertIsNone(paired_status_phases(req, json.dumps(reply), None))
        self.assertIsNone(paired_status_phases(req, "not-json", 1000))
        for change in ({"operation": "provider_call"}, {"arguments": {"x": 1}},
                       {"tool": "tasks"}, {"node": "gway-002"}):
            with self.subTest(change=change):
                self.assertIsNone(paired_status_phases(
                    json.dumps({**json.loads(req), **change}), json.dumps(reply), 1000))

    def test_node_does_not_attach_timing_to_other_scope_or_node(self):
        for change in ({"operation": "provider_call"}, {"node": "gway-002"},
                       {"tool": "tasks"}, {"arguments": {"x": 1}}):
            req = {"node": NODE, "request_id": "a" * 32, **RPC, **change}
            with (self.subTest(change=change), patch("gway_remote.node_exec_protocol.require_account"),
                  patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                        return_value=[REG]),
                  patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                        return_value=RESULT)):
                reply = serve_one(json.dumps(req).encode(), hostname=req["node"])
                self.assertNotIn("agentops_status_timing", reply)
