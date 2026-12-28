"""Exercise the installed relay entry point without an SSH server or privileges."""
import json
import unittest
from unittest.mock import patch

from gway_remote import node_exec_protocol as wire
from gway_remote.mcp_node_providers import NodeProviderError
from gway_remote.mcp_source_registry import SourceRegistration


class AdministrativeProviderTests(unittest.TestCase):
    def setUp(self):
        self.exe = "/opt/example/bin/maintain"
        fixed = SourceRegistration("example", "f"*40, self.exe, (self.exe,),
                                   "operator", True, administrative_tool="maintain")
        self.req = dict(node="gway-001", request_id="a"*32, operation="provider_call",
                        provider="example", tool="maintain", arguments={})
        self.declaration = {"name": "maintain", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}}
        import contextlib
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(wire, "require_account"))
        stack.enter_context(patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                                return_value=(fixed,)))
        stack.enter_context(patch("gway_remote.mcp_node_providers._node_registration",
                                side_effect=lambda reg: reg))
        stack.enter_context(patch("gway_remote.mcp_node_providers.list_source_tools",
                                return_value=[self.declaration]))
        self.session = stack.enter_context(patch("gway_remote.mcp_source_stdio._Session"))
        self.client = self.session.return_value.__enter__.return_value
        self.client.request.side_effect = [{"tools": [self.declaration]}, {"content": []}]

    def invoke(self, trusted=True, **fields):
        return wire.serve_one(json.dumps(dict(self.req, **fields)).encode(),
                              hostname="gway-001", trusted_relay=trusted)

    def test_execute_correlated_once(self):
        result = self.invoke()
        self.assertEqual(result["request_id"], "a"*32)
        self.client.request.assert_called_with("a"*32, "tools/call",
                                               {"name": "maintain", "arguments": {}})
        self.assertEqual(self.client.request.call_count, 2)

    def test_denied_before_call(self):
        for args in (dict(trusted=False), dict(node="gway-009"), dict(operation="provider_read"),
                     dict(request_id="000"), dict(tool="other"), dict(arguments={"command": "ignored"}),
                     dict(authorized_scope="execute")):
            with self.subTest(args=args), self.assertRaises((PermissionError, ValueError, NodeProviderError)):
                self.invoke(**args)
        self.session.assert_not_called()

    def test_catalog_cannot_downgrade(self):
        self.declaration["annotations"]["readOnlyHint"] = True
        with self.assertRaises(NodeProviderError):
            self.invoke()
        self.session.assert_not_called()

    def test_never_accept_extra_argv(self):
        with self.assertRaises(ValueError):
            SourceRegistration("example", "a"*40, self.exe, (self.exe, "-c"),
                               "operator", True, administrative_tool="maintain")
