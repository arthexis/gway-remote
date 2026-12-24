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
        _, status = discover_node(self.transport, 'gway-001')
        self.assertEqual(status['state'], 'denied')
        self.assertEqual(self.transport.invoke.call_count, 1)

    def test_invalid_catalog_not_retried(self):
        self.transport.invoke.side_effect = None
        self.transport.invoke.return_value = {'node':'gway-004','providers':[]}
        with self.assertRaises(ValueError):
            discover_node(self.transport, 'gway-001')
        self.assertEqual(self.transport.invoke.call_count, 1)


    def test_expired_or_unknown_route_is_not_authorized(self):
        self.fed.discover()
        self.failed = True
        self.fed._prior['gway-001'] = (-301, {'agentops__status':'read'})
        _, routes = self.fed.discover()
        self.assertFalse(routes.temporarily_unavailable('agentops__status', {'node':'gway-001'}))
        self.assertFalse(routes.temporarily_unavailable('unknown__status', {'node':'gway-001'}))

    def test_monitor_persists_outage_and_recovery(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from gway_remote.periodic_execution_health import monitor_federation
        from gway_remote.watchtower_exec_transport import RequestLedger, MultiNodeTransport

        with TemporaryDirectory() as tmp:
            transport = Mock()
            transport.node = SimpleNamespace(node='gway-001', host_key_sha256='a'*64)
            execution = SimpleNamespace(ledger=RequestLedger(Path(tmp)/'ledger.sqlite3'),
                relay=SimpleNamespace(transport=MultiNodeTransport({'gway-001':transport})))
            with patch('gway_remote.periodic_execution_health.current_slot', side_effect=[100,101,102,103]), \
                 patch('gway_remote.mcp_gateway_federation.discover_node') as probe:
                probe.side_effect = [
                    (reply('gway-001'), {'state':'available','category':'ok','provider_count':1,'declared_provider_count':1}),
                    (None, {'state':'unavailable','category':'timeout'}),
                    ({'node':'gway-001','providers':[]}, {'state':'available','category':'ok','provider_count':0,'declared_provider_count':0}),
                    (reply('gway-001'), {'state':'available','category':'ok','provider_count':1,'declared_provider_count':1})]
                self.assertEqual(monitor_federation(execution)['gway-001']['state'],'available')
                self.assertEqual(monitor_federation(execution)['gway-001']['state'],'unavailable')
                self.assertEqual(monitor_federation(execution)['gway-001']['state'],'degraded')
                self.assertTrue(monitor_federation(execution)['gway-001']['recovered'])
            with execution.ledger.connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM periodic_federation_receipts').fetchone()[0],4)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM requests').fetchone()[0],0)
            transport.invoke.assert_not_called()
