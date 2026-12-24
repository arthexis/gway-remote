"""Scoped PDF deadline and concurrent live discovery regressions."""
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, Mock

from gway_remote.mcp_gateway_federation import FederatedProviders
from gway_remote.mcp_node_providers import provider_call
from tests.core.test_mcp_odoo_crm_deadline import REG


class PdfDeadlineTests(unittest.TestCase):
    def test_only_odoo_pdf_gets_longer_stdio(self):
        from dataclasses import replace
        decl = {"name": "quotation_pdf", "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True, "destructiveHint": False}}
        with patch("gway_remote.mcp_node_providers._node_registration",
                   side_effect=lambda r: r), patch(
                   "gway_remote.mcp_node_providers.list_source_tools", return_value=[decl]), patch(
                   "gway_remote.mcp_node_providers.call_source_tool", return_value={}) as call:
            for scope in ("read", "execute"):
                provider_call([REG], provider="odoo", tool="quotation_pdf",
                              arguments={"id": 1}, authorized_scope=scope)
                self.assertEqual(call.call_args.kwargs["timeout"], 30)
            other = replace(REG, source_id="other")
            provider_call([other], provider="other", tool="quotation_pdf",
                          arguments={"id": 1}, authorized_scope="read")
            self.assertNotIn("timeout", call.call_args.kwargs)


class DiscoveryTests(unittest.TestCase):
    def test_overlapping_probes_share_only_inflight_work(self):
        transport = Mock()
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",))
        entered, release, follower_waiting = threading.Event(), threading.Event(), threading.Event()
        reply = {"node": "gway-001", "providers": []}
        result = (reply, {"state": "available"})
        def probe(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test synchronization failed")
            return result
        from concurrent.futures import Future
        class ObservedFuture(Future):
            def result(self, timeout=None):
                follower_waiting.set()
                return super().result(timeout)
        with patch("gway_remote.mcp_gateway_federation.discover_node", side_effect=probe) as discover, patch(
                "gway_remote.mcp_gateway_federation.Future", ObservedFuture), ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(federation._discover_shared, "gway-001")
            try:
                self.assertTrue(entered.wait(5))
                two = pool.submit(federation._discover_shared, "gway-001")
                self.assertTrue(follower_waiting.wait(5))
            finally:
                release.set()
            self.assertEqual(one.result(5), result)
            self.assertEqual(two.result(5), result)
            self.assertEqual(discover.call_count, 1)
            self.assertEqual(federation._discover_shared("gway-001"), result)
            self.assertEqual(discover.call_count, 2)
