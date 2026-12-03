"""Trusted targeted Odoo discovery compatibility and scope tests."""
import unittest
from unittest.mock import Mock, patch

from gway_remote.mcp_gateway_federation import FederatedProviders
from gway_remote.mcp_node_providers import provider_list
from gway_remote.mcp_provider_selection import validate_tool_hint
from tests.test_mcp_node_providers import REG, READ


class OdooTargetedDiscoveryTests(unittest.TestCase):
    def test_only_odoos_exact_tool_hint(self):
        for selection, tool in ((["repo"], "read"), (["odoo", "repo"], "read"),
                                (["odoo"], "../read"), (["odoo"], [])):
            with self.assertRaises(ValueError):
                validate_tool_hint(selection, tool)

    def test_node_catalog_gets_exact_hint(self):
        with patch("gway_remote.mcp_node_providers._catalog",
                   return_value={"read": [READ], "execute_required": []}) as probe:
            reply = provider_list([REG], node_id="gway-001",
                                  selection=["odoo"], requested_tool="customer_search")
        probe.assert_called_once_with(REG, "customer_search")
        self.assertTrue(reply["providers"][0]["supports_provider_select_tool"])

    def test_live_transport_hint_is_negotiated_not_authority(self):
        transport = Mock()
        enabled = False
        def invoke(node, request, *, trusted_scope):
            self.assertEqual(trusted_scope, "read")
            return {"node": node, "providers": [
                {"node": node, "provider": "odoo", "revision": "a"*40, "status": "available",
                 "supports_provider_read": True, "supports_provider_select": True,
                 "supports_provider_select_tool": enabled, "tools": [READ]}]}
        transport.invoke.side_effect = invoke
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",),
                                       canonical=True)
        federation.discover()
        transport.invoke.reset_mock()
        federation.discover_for_call("odoo__customer_search")
        transport.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_select", "providers": ["odoo"]}, trusted_scope="read")
        enabled = True
        federation.discover()
        transport.invoke.reset_mock()
        _, routes = federation.discover_for_call("odoo__customer_search")
        transport.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_select_tool", "providers": ["odoo"],
            "tool": "customer_search"}, trusted_scope="read")
        self.assertEqual(routes["odoo__customer_search"][3], "read")
