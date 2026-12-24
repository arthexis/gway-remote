"""Deterministic discovery scheduling and timing checks for #820."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gway_remote import mcp_node_providers as node
from gway_remote.mcp_gateway_federation import discover_node


class DiscoveryScheduleTests(unittest.TestCase):
    def run_batch(self, selection=None):
        names = ["demo", "liturgia", "ocpp", "odoo", "webos", "extra"]
        registrations = [SimpleNamespace(source_id=name, revision="a" * 40, enabled=True)
                         for name in names]
        registrations.append(SimpleNamespace(source_id="disabled", enabled=False))
        submitted = []

        def catalog(registration):
            if registration.source_id == "ocpp":
                raise node.NodeProviderError("provider_unavailable")
            return {"read": [], "execute_required": []}

        from concurrent.futures import ThreadPoolExecutor

        class RecordingPool(ThreadPoolExecutor):
            def submit(self, fn, registration):
                submitted.append(registration.source_id)
                return super().submit(fn, registration)

        with patch("concurrent.futures.ThreadPoolExecutor", RecordingPool), \
                patch.object(node, "_catalog", side_effect=catalog) as inspect:
            report = node.provider_list(registrations, node_id="gway-001", selection=selection)
        self.assertEqual(inspect.call_count, len(submitted))
        return submitted, report["providers"]

    def test_full_batch_submits_expensive_providers_first_and_returns_registry_order(self):
        submitted, rows = self.run_batch()
        self.assertEqual(submitted, ["odoo", "ocpp", "webos", "liturgia", "demo", "extra"])
        self.assertEqual([r["provider"] for r in rows],
                         ["demo", "liturgia", "ocpp", "odoo", "webos", "extra"])
        self.assertEqual([r["provider"] for r in rows if r["status"] == "unavailable"], ["ocpp"])
        self.assertEqual(len({r["discovery_batch_ms"] for r in rows}), 1)

    def test_selective_batch_keeps_order_and_never_expands(self):
        submitted, rows = self.run_batch(["extra", "odoo", "liturgia", "demo"])
        self.assertEqual(submitted, ["demo", "liturgia", "odoo", "extra"])
        self.assertEqual([r["provider"] for r in rows], submitted)

    def timing(self, values, retry=False):
        transport = Mock()
        rows = []
        for i, value in enumerate(values):
            row = dict(provider=f"demo{i}", node="gway-001", status="available",
                       revision="a" * 40, tools=[], discovery_ms=30)
            if value is not None:
                row["discovery_batch_ms"] = value
            rows.append(row)
        reply = {"node": "gway-001", "providers": rows}
        transport.invoke.side_effect = [OSError(), reply] if retry else [reply]
        with patch("gway_remote.mcp_gateway_federation.time.monotonic", side_effect=[0, .125, .125]):
            return discover_node(transport, "gway-001")[1]

    def test_wall_time_is_not_sum_of_parallel_work(self):
        result = self.timing([40, 40])
        self.assertEqual(result["provider_batch_ms"], 40)
        self.assertEqual(result["outside_provider_batch_ms"], 85)

    def test_invalid_legacy_or_retried_observations_omit_breakdown(self):
        for pair in ([None, None], [40, None], [40, 41], [20, 20], [126, 126],
                     [False, False], ["private", "private"]):
            with self.subTest(pair=pair):
                report = self.timing(pair)
                self.assertNotIn("provider_batch_ms", report)
                self.assertNotIn("outside_provider_batch_ms", report)
                self.assertNotIn("private", str(report))
        self.assertNotIn("provider_batch_ms", self.timing([40, 40], retry=True))
