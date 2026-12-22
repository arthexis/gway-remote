"""Version evidence belongs to the current public catalog, never to admission."""
import unittest

from gway_remote.mcp_bearer_gateway import federated_source_status
from gway_remote.mcp_gateway_federation import FederatedProviders


class Transport:
    def __init__(self):
        self.pins = {"gway-001": "a" * 40, "gway-002": "b" * 40}
        self.calls = []
        self.down = set()
        self.conflict = False

    def invoke(self, node, request, *, trusted_scope):
        self.calls.append((node, request["operation"], trusted_scope))
        schema = {"type": "object", "properties": {}}
        if self.conflict and node == "gway-002":
            schema["properties"]["extra"] = {"type": "boolean"}
        available = node not in self.down
        tools = [{"name": "info", "description": "Info", "inputSchema": schema,
                  "annotations": {"readOnlyHint": True}}]
        return {"node": node, "providers": [{
            "provider": "demo", "node": node, "revision": self.pins[node],
            "status": "available" if available else "unavailable",
            "tools": tools if available else [],
        }]}


class ProviderVersionTests(unittest.TestCase):
    def setUp(self):
        self.transport = Transport()
        self.federation = FederatedProviders(transport=self.transport, canonical=True,
                                             nodes=lambda: tuple(self.transport.pins))

    def status(self):
        return federated_source_status(self.federation)

    def test_exact_per_node_pin_without_legacy_alias_duplication(self):
        report = self.status()
        rows = report["sources"]
        self.assertFalse(report["partial"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(report["legacy_alias_count"], 1)
        self.assertEqual({r["node"]: r["registration_revision"] for r in rows},
                         self.transport.pins)
        self.assertEqual(len({r["contract_sha256"] for r in rows}), 1)
        self.assertEqual(len(rows[0]["contract_sha256"]), 64)
        self.assertCountEqual(self.transport.calls, [(n, "provider_list", "read")
                                                     for n in self.transport.pins])

    def test_untrusted_or_missing_version_never_reuses_previous(self):
        self.status()
        self.transport.pins["gway-001"] = "private-path"
        report = self.status()
        self.assertNotIn("private-path", str(report))
        row = next(x for x in report["sources"] if x["node"] == "gway-001")
        self.assertIsNone(row["registration_revision"])
        self.transport.down.add("gway-002")
        report = self.status()
        self.assertTrue(report["partial"])
        self.assertEqual([x["node"] for x in report["sources"]], ["gway-001"])

    def test_conflicts_are_visible_without_exposing_withheld_contract(self):
        self.transport.conflict = True
        report = self.status()
        self.assertEqual(report["withheld_contract_count"], 1)
        self.assertTrue(report["partial"])
        self.assertEqual(report["sources"], [])
        self.assertNotIn("extra", str(report))

    def test_contract_digest_is_order_independent_but_scope_sensitive(self):
        from gway_remote.mcp_catalog_diagnostics import contract_fingerprint
        first = {"a": ["read", {"type": "object"}], "b": ["execute", {}]}
        second = dict(reversed(list(first.items())))
        self.assertEqual(contract_fingerprint(first), contract_fingerprint(second))
        second["b"] = ["read", {}]
        self.assertNotEqual(contract_fingerprint(first), contract_fingerprint(second))
        self.assertIsNone(contract_fingerprint({"unknown": ["read", None]}))

    def test_policy_exclusion_does_not_create_a_missing_provider(self):
        self.transport.supports_discovery = lambda node: node == "gway-001"
        report = self.status()
        self.assertFalse(report["partial"])
        self.assertEqual(report["node_discovery"]["gway-002"]["state"], "excluded")
        self.assertEqual(self.transport.calls, [("gway-001", "provider_list", "read")])
