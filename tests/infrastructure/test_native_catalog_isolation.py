"""Invalid provider declarations cannot erase the independent native catalog."""
import unittest

from gway_remote.mcp_gateway_catalog import effective_catalog, NODE_TOOLS, EXEC_TOOLS
from gway_remote.mcp_federated_catalog import FederationError
from gway_remote.mcp_gateway_federation import FederatedProviders
from tests.helpers.mcp_provider import InvocationSpy


class NativeCatalogIsolationTests(unittest.TestCase):
    def test_malformed_federation_keeps_native_declarations_at_same_scope(self):
        transport = InvocationSpy(response={"node": "wrong", "providers": []})
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",))
        with self.assertLogs("gway_remote.mcp_gateway_catalog", level="WARNING") as logs:
            tools, projection = effective_catalog([], federation=federation, execution=object())
        expected, healthy = effective_catalog([], execution=object())
        self.assertEqual(tools, expected)
        self.assertEqual(projection["tools"], healthy["tools"])
        self.assertTrue(projection["partial"])
        self.assertEqual(projection["federation_status"], "invalid_catalog")
        self.assertEqual({row["name"] for row in projection["tools"]},
                         {row["name"] for row in NODE_TOOLS + EXEC_TOOLS})
        self.assertTrue(all(row["origin"] == "builtin" for row in projection["tools"]))
        self.assertIn("native_only=true", " ".join(logs.output))
        self.assertNotIn("wrong", " ".join(logs.output))
        # The strict federated discovery path is still blocked. No route or
        # provider operation is invoked by native-only catalog fallback.
        with self.assertRaises(FederationError):
            federation.discover()

    def test_no_execute_backend_does_not_add_execute_tools(self):
        transport = InvocationSpy(response={"node": "wrong", "providers": []})
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",))
        tools, projection = effective_catalog([], federation=federation, execution=None)
        self.assertEqual({t["name"] for t in tools}, {t["name"] for t in NODE_TOOLS})
        self.assertTrue(all(row["required_scope"] == "gway:read" for row in projection["tools"]))
        self.assertTrue(projection["partial"])

    def test_invalid_native_backend_still_refuses(self):
        with self.assertRaises(ValueError):
            effective_catalog([{"name": "node_list"}], execution=object())


    def test_invalid_data_exception_does_not_erase_native_declarations(self):
        class Invalid:
            def discover(self, builtins=()):
                raise KeyError("private detail not for callers")
        tools, projection = effective_catalog([], federation=Invalid())
        self.assertTrue(projection["partial"])
        self.assertIn("node_list", {t["name"] for t in tools})
        self.assertNotIn("private detail", str(projection))
