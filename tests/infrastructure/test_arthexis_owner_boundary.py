"""Drive calls require the existing verified owner transport, never legacy RPC."""
import unittest
from unittest.mock import Mock

from gway_remote.mcp_federated_catalog import FederationError, route_provider_call
from gway_remote.mcp_node_providers import NodeProviderError, provider_call
from gway_remote.mcp_owner_bound_wire import make_payload, validate
from gway_remote.mcp_principal_admission import owner_bound


class ArthexisOwnerBoundaryTests(unittest.TestCase):
    def test_read_and_write_use_only_principal_transport(self):
        self.assertTrue(owner_bound("arthexis"))
        for tool, scope in (("arthexis_drive_inspect", "read"),
                            ("arthexis_drive_prepare", "execute")):
            name = "arthexis__" + tool
            routes = {name: ("gway-001", "arthexis", tool, scope, True)}
            legacy = Mock()
            bound = Mock(return_value={"ok": True})
            args = {"drive_id": "fixture"}
            def call(arguments, **kw):
                return route_provider_call(routes, name, arguments,
                                           authorized_scope=scope, invoke=legacy, **kw)
            with self.assertRaises(PermissionError):
                call(args, invoke_principal=bound)
            with self.assertRaises(FederationError):
                call(args, verified_principal="a"*24)
            with self.assertRaises(PermissionError):
                call({**args, "principal": "b"*24}, verified_principal="a"*24,
                     invoke_principal=bound)
            self.assertEqual(call(args, verified_principal="a"*24, invoke_principal=bound),
                             {"ok": True})
            bound.assert_called_once_with("gway-001", {
                "provider": "arthexis", "tool": tool, "arguments": args,
            }, trusted_scope=scope, verified_principal="a"*24)
            legacy.assert_not_called()
            payload = make_payload("gway-001", {
                "provider": "arthexis", "tool": tool, "arguments": args,
            }, scope, "a"*24, "c"*32, now=1000)
            self.assertEqual(validate(payload, "gway-001", now=1000), scope)
            self.assertNotIn("principal", payload["arguments"])
            with self.assertRaises(PermissionError):
                validate({**payload, "arguments": {}}, "gway-001", now=1000)
            with self.assertRaisesRegex(NodeProviderError, "principal_bound_transport_required"):
                provider_call([], provider="arthexis", tool=tool,
                              arguments=args, authorized_scope=scope)

    def test_read_cannot_prepare(self):
        name = "arthexis__arthexis_drive_prepare"
        routes = {name: ("gway-001", "arthexis", "arthexis_drive_prepare", "execute", True)}
        legacy, bound = Mock(), Mock()
        with self.assertRaises(PermissionError):
            route_provider_call(routes, name, {}, authorized_scope="read", invoke=legacy,
                                verified_principal="a"*24, invoke_principal=bound)
        legacy.assert_not_called()
        bound.assert_not_called()
