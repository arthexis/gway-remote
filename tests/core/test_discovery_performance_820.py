"""Bounded parallel discovery and explicit relay-only policy projection (#820)."""
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from gway_remote.mcp_gateway_federation import FederatedProviders, discover_node
from gway_remote.mcp_node_providers import provider_list
from gway_remote.mcp_provider_transport import ProviderTransport
from tests.test_mcp_node_providers import REG, READ
from tests.test_mcp_multinode_federation import reply


class DiscoveryPerformanceTests(unittest.TestCase):
    def test_provider_discovery_overlaps_and_preserves_order(self):
        barrier = threading.Barrier(3, timeout=3)
        registrations = [replace(REG, source_id=name) for name in ('aaa', 'bbb', 'ccc')]
        def catalog(reg):
            barrier.wait()
            return {'read': [READ], 'execute_required': []}
        with patch('gway_remote.mcp_node_providers._catalog', side_effect=catalog):
            result = provider_list(registrations, node_id='gway-001')
        self.assertEqual([p['provider'] for p in result['providers']], ['aaa','bbb','ccc'])
        self.assertTrue(all(p['status'] == 'available' and p['discovery_ms'] >= 0
                            for p in result['providers']))

    def test_node_discovery_overlaps_and_remains_live(self):
        barrier = threading.Barrier(2, timeout=3)
        transport = Mock()
        def invoke(node, request, *, trusted_scope):
            barrier.wait()
            self.assertEqual(request, {'operation': 'provider_list'})
            self.assertEqual(trusted_scope, 'read')
            return reply(node)
        transport.invoke.side_effect = invoke
        federation = FederatedProviders(transport=transport, nodes=lambda: ('gway-001','gway-004'), canonical=True)
        _, routes = federation.discover()
        self.assertEqual(set(routes['agentops__status'][5]), {'gway-001','gway-004'})
        self.assertEqual(transport.invoke.call_count, 2)

    def test_relay_excluded_without_invocation_or_grant(self):
        adapter = ProviderTransport(Mock())
        with patch.object(adapter, 'invoke') as invoke:
            response, status = discover_node(adapter, 'ocpp-abb-1')
        self.assertIsNone(response)
        self.assertEqual(status['state'], 'excluded')
        self.assertEqual(status['attempts'], 0)
        invoke.assert_not_called()
