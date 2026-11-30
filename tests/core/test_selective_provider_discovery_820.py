"""Selective discovery retains live declarations and canonical route checks."""
import unittest
from unittest.mock import Mock, patch

from gway_remote.mcp_gateway_federation import FederatedProviders
from gway_remote.mcp_provider_selection import source_candidates, validate_selection
from gway_remote.mcp_node_providers import provider_list
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.mcp_federated_catalog import FederationError


def declaration(name, write=False):
    return {"name": name, "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": not write}}


class SelectiveDiscoveryTests(unittest.TestCase):
    def test_select_only_requested_provider(self):
        regs = [SourceRegistration(s, "a"*40, "/usr/bin/fixture",
                                   ("/usr/bin/fixture",), "arthe", True)
                for s in ("repo", "odoo")]
        with patch("gway_remote.mcp_node_providers._catalog",
                   return_value={"read": [declaration("read")], "execute_required": []}) as probe:
            result = provider_list(regs, node_id="gway-001", selection=["repo"])
        self.assertEqual([p["provider"] for p in result["providers"]], ["repo"])
        self.assertTrue(result["providers"][0]["supports_provider_select"])
        probe.assert_called_once_with(regs[0])

    def test_invalid_selection(self):
        for value in ([], ["repo", "repo"], ["../repo"], "repo", ["a"]):
            with self.assertRaises(ValueError):
                validate_selection(value)

    def test_alias_candidates(self):
        self.assertEqual(source_candidates("gway_004_repo__read", ["gway-001", "gway-004"]),
                         ("gway_004_repo", "repo"))

    def test_ambiguous_separator_falls_back_to_full(self):
        self.assertIsNone(source_candidates("repo__foo__bar", ["gway-001"]))

    def test_live_scope_change_and_removal(self):
        state = {"write": False, "removed": False}
        transport = Mock()
        def invoke(node, request, *, trusted_scope):
            names = [] if state["removed"] else ["repo"]
            names += ["odoo"]
            if request["operation"] == "provider_select":
                names = [n for n in names if n in request["providers"]]
            return {"node": node, "providers": [
                {"node": node, "provider": n, "revision": "a"*40, "status": "available",
                 "supports_provider_read": True, "supports_provider_select": True,
                 "tools": [declaration("read", state["write"] if n == "repo" else False)]}
                for n in names]}
        transport.invoke.side_effect = invoke
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",),
                                       canonical=True)
        federation.discover()
        transport.invoke.reset_mock()
        state["write"] = True
        _, routes = federation.discover_for_call("repo__read")
        transport.invoke.assert_called_once_with("gway-001",
            {"operation": "provider_select", "providers": ["repo"]}, trusted_scope="read")
        self.assertEqual(routes["repo__read"][3], "execute")
        state["removed"] = True
        _, routes = federation.discover_for_call("repo__read")
        self.assertNotIn("repo__read", routes)
        self.assertNotIn("odoo__read", routes)

    def test_cross_node_contract_still_rejected(self):
        transport = Mock()
        state = {"mismatch": False}
        def invoke(node, request, *, trusted_scope):
            return {"node": node, "providers": [
                {"node": node, "provider": "repo", "revision": "a"*40,
                 "status": "available", "supports_provider_read": True,
                 "supports_provider_select": True,
                 "tools": [declaration("read", state["mismatch"] and node == "gway-004")]}]}
        transport.invoke.side_effect = invoke
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001","gway-004"), canonical=True)
        federation.discover()
        state["mismatch"] = True
        with self.assertRaises(FederationError):
            federation.discover_for_call("repo__read")
