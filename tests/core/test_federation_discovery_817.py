"""Regression for transient provider discovery (#817)."""
import subprocess
import unittest
from unittest.mock import Mock

from gway_remote.mcp_gateway_federation import FederatedProviders, discover_node


def reply(node):
    return {'node': node, 'providers': [{
        'provider': 'agentops', 'node': node, 'revision': 'test',
        'status': 'available', 'supports_provider_read': True,
        'tools': [{'name': 'status', 'description': 'read',
                   'inputSchema': {'type': 'object'},
                   'annotations': {'readOnlyHint': True, 'destructiveHint': False}}]}]}


class Federation817Tests(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.failed = False
        self.calls = []
        def invoke(node, request, *, trusted_scope):
            self.calls.append((node, request, trusted_scope))
            if node == 'gway-001' and self.failed:
                raise subprocess.TimeoutExpired('redacted', 1)
            return reply(node)
        self.transport.invoke.side_effect = invoke
        self.fed = FederatedProviders(transport=self.transport,
                                      nodes=lambda: ('gway-001', 'gway-004'),
                                      canonical=True)

    def test_transient_recovery(self):
        self.transport.invoke.side_effect = [TimeoutError(), reply('gway-001')]
        _, status = discover_node(self.transport, 'gway-001')
        self.assertEqual(status['attempts'], 2)
        self.assertEqual(status['state'], 'available')

    def test_isolation_and_recovery(self):
        self.fed.discover()
        self.failed = True
        _, routes = self.fed.discover()
        self.assertEqual(routes.health['gway-001']['state'], 'unavailable')
        self.assertEqual(routes.health['gway-004']['state'], 'available')
        self.assertTrue(routes.temporarily_unavailable('agentops__status', {'node':'gway-001'}))
        self.assertFalse(routes.temporarily_unavailable('agentops__status', {'node':'gway-004'}))
        self.assertFalse(routes.temporarily_unavailable('unknown__status', {'node':'gway-001'}))
        self.assertNotIn('gway-001', routes['agentops__status'][5])
        self.failed = False
        _, routes = self.fed.discover()
        self.assertFalse(routes.temporarily_unavailable('agentops__status', {'node':'gway-001'}))

    def test_permission_not_retried(self):
        self.transport.invoke.side_effect = PermissionError('private')
        with self.assertRaises(PermissionError):
            self.fed.discover()
        self.assertEqual(self.transport.invoke.call_count, 1)

    def test_invalid_catalog_not_retried(self):
        self.transport.invoke.side_effect = None
        self.transport.invoke.return_value = {'node':'gway-004','providers':[]}
        with self.assertRaises(ValueError):
            self.fed.discover()
        self.assertEqual(self.transport.invoke.call_count, 1)
