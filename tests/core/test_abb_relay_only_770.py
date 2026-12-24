"""Named production relay: exact target, existing authentication, exec only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from gway_remote.node_exec_contract import (validate_command, RELAY_ONLY_OPERATIONS,
    ABB_DEPLOYMENT_OPERATIONS, ABB_PROVIDER_READ_OPERATIONS, abb_ocpp_registration)
from gway_remote.node_exec_protocol import serve_one, OPERATIONS
from gway_remote.watchtower_exec_transport import SSHTransport, RequestLedger

NODE = 'ocpp-abb-1'
RID = 'a' * 32
OCPP_FIXTURE_READS = {'charger_list', 'new_connector_read'}


class AbbRelayTests(unittest.TestCase):
    def test_exact_named_host_contract(self):
        self.assertEqual(validate_command(NODE, 'hostname'), 'hostname')
        for node in ('ocpp-abb-2', 'gelectriic.com', 'ocpp-abb-1\n', 'watchtower'):
            with self.subTest(node=node), self.assertRaises(ValueError):
                validate_command(node, 'hostname')

    def test_node_binding_and_allowed_submit(self):
        jobs = Mock()
        raw = json.dumps(dict(operation='submit', node=NODE, request_id=RID, command='hostname')).encode()
        with patch('gway_remote.node_exec_protocol.require_account'):
            self.assertEqual(serve_one(raw, jobs=jobs, hostname=NODE)['status'], 'accepted')
            with self.assertRaises(PermissionError):
                serve_one(raw, jobs=jobs, hostname='gway-001')
        jobs.submit.assert_called_once_with(NODE, 'hostname', request_id=RID)

    def test_all_other_operations_denied_before_dispatch(self):
        for op in sorted(set(OPERATIONS) - RELAY_ONLY_OPERATIONS - ABB_PROVIDER_READ_OPERATIONS - ABB_DEPLOYMENT_OPERATIONS):
            with self.subTest(op=op):
                payload = {key: None for key in OPERATIONS[op]}
                payload.update(operation=op, node=NODE, request_id=RID)
                jobs = Mock()
                with patch('gway_remote.node_exec_protocol.require_account'), self.assertRaisesRegex(PermissionError, 'relay-only'):
                    serve_one(json.dumps(payload).encode(), jobs=jobs, hostname=NODE)
                self.assertFalse(jobs.mock_calls)

    def test_only_feed_provisioning_is_added(self):
        self.assertEqual(RELAY_ONLY_OPERATIONS, frozenset({
            'submit', 'result', 'cancel', 'limits', 'periodic_health_submit',
            'periodic_health_result', 'feed_provision_status', 'feed_provision_install',
        }))

    def test_feed_status_binds_exact_abb_node(self):
        raw = json.dumps(dict(operation='feed_provision_status', node=NODE,
                              request_id=RID)).encode()
        with patch('gway_remote.node_exec_protocol.require_account'), \
             patch('gway_remote.activity_feed_provision_node.status',
                   return_value={'configured': False}) as status:
            response = serve_one(raw, hostname=NODE)
            self.assertEqual(response, {'node': NODE, 'request_id': RID,
                                        'result': {'configured': False}})
            status.assert_called_once_with(NODE)
            with self.assertRaises(PermissionError):
                serve_one(raw, hostname='gway-001')

    def test_feed_install_uses_existing_private_handler(self):
        payload = dict(operation='feed_provision_install', node=NODE,
                       request_id=RID, principal='b'*24, credential='test-fixture')
        with patch('gway_remote.node_exec_protocol.require_account'), \
             patch('gway_remote.activity_feed_provision_node.install',
                   return_value={'configured': True}) as install:
            response = serve_one(json.dumps(payload).encode(), hostname=NODE)
            self.assertEqual(response['result'], {'configured': True})
            install.assert_called_once_with(NODE, 'b'*24, 'test-fixture')

    def test_transport_denies_unapproved_deploy_before_ssh(self):
        pinned = Mock(node=NODE)
        run = Mock()
        transport = SSHTransport(pinned, run=run)
        with self.assertRaisesRegex(PermissionError, 'deployment_permission_denied'):
            transport.invoke(dict(operation='deployment_preview', node=NODE, request_id=RID, application='ocpp_csms'))
        run.assert_not_called()

    def test_deployment_ledger_rejects_unapproved_abb_application(self):
        with TemporaryDirectory() as root:
            ledger = RequestLedger(Path(root) / 'requests.sqlite3')
            with self.assertRaisesRegex(PermissionError, 'deployment_permission_denied'):
                ledger.reserve_deployment(request_id=RID, node=NODE, application='ocpp_csms', revision='b'*40, principal='test', host_key_sha256='c'*64, expires_at='unused')


def _registration(*, execute=False, source="ocpp"):
    from gway_remote.mcp_source_registry import SourceRegistration
    executable = "/home/ubuntu/.local/share/ocpp-csms/releases/" + "b"*12 + "/venv/bin/ocpp-csms-mcp"
    argv = (executable, "--data-dir", "/home/ubuntu/ocpp-csms-data/schemas/8")
    return SourceRegistration(source, "b"*40, executable,
                              argv + (("--enable-execute",) if execute else ()),
                              "ubuntu", True)


def _catalog(*, node=NODE, extra=False):
    tools = [{"name": name, "description": name, "inputSchema": {"type": "object"},
              "annotations": {"readOnlyHint": True, "destructiveHint": False}}
             for name in sorted(OCPP_FIXTURE_READS)]
    if extra:
        tools.append({"name": "reset", "inputSchema": {"type": "object"}})
    return {"node": node, "providers": [{"provider": "ocpp", "node": node,
            "revision": "b"*40, "status": "available",
            "supports_provider_read": True, "tools": tools}]}


class AbbReadOnlyTests(unittest.TestCase):
    def request(self, operation, **fields):
        return dict(operation=operation, node=NODE, request_id=RID, **fields)

    def test_manifest_exact_read_only(self):
        self.assertTrue(abb_ocpp_registration(_registration()))
        self.assertFalse(abb_ocpp_registration(_registration(execute=True)))
        self.assertFalse(abb_ocpp_registration(_registration(source="odoo")))

    def test_untrusted_relay_cannot_discover_or_read(self):
        for payload in (self.request("provider_list"),
                        self.request("provider_read", provider="ocpp",
                                     tool="charger_list", arguments={})):
            with patch("gway_remote.node_exec_protocol.require_account"), self.assertRaisesRegex(PermissionError, "trusted relay"):
                serve_one(json.dumps(payload).encode(), hostname=NODE)

    def test_both_boundaries_deny_all_other_providers_and_execute(self):
        for op, provider, tool in (("provider_read", "odoo", "charger_list"),
                                    ("provider_call", "ocpp", "charger_list")):
            payload = self.request(op, provider=provider, tool=tool, arguments={})
            run = Mock()
            with self.assertRaisesRegex(PermissionError, "relay-only"):
                SSHTransport(Mock(node=NODE), run=run).invoke(payload)
            run.assert_not_called()
            with patch("gway_remote.node_exec_protocol.require_account"), self.assertRaisesRegex(PermissionError, "relay-only"):
                serve_one(json.dumps(payload).encode(), hostname=NODE, trusted_relay=True)

    def test_node_filters_registration_before_discovery(self):
        good = _registration()
        with patch("gway_remote.node_exec_protocol.require_account"), \
             patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                   return_value=(good, _registration(source="odoo"), _registration(execute=True))), \
             patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                   return_value=_catalog()) as dispatch:
            result = serve_one(json.dumps(self.request("provider_list")).encode(),
                               hostname=NODE, trusted_relay=True)
            self.assertEqual(result["result"], _catalog())
            dispatch.assert_called_once_with((good,), {"operation": "provider_list"},
                                             node_id=NODE, trusted_scope="read")
            dispatch.return_value = _catalog(extra=True)
            with self.assertRaisesRegex(PermissionError, "catalog denied"):
                serve_one(json.dumps(self.request("provider_list")).encode(),
                          hostname=NODE, trusted_relay=True)

    def test_gateway_dynamic_tools_no_new_alias_and_no_execute_transport(self):
        from gway_remote.mcp_federated_catalog import catalog_from_nodes, route_provider_call
        from gway_remote.mcp_node_routing import canonical_catalog
        tools, routes = catalog_from_nodes((), {"gway-001": _catalog(node="gway-001"), NODE: _catalog()})
        public, routed = canonical_catalog((), tools, routes, legacy_aliases=True)
        self.assertEqual({t["name"] for t in public}, {"ocpp__" + name for name in OCPP_FIXTURE_READS})
        self.assertEqual(set(routed["ocpp__charger_list"][5]), {"gway-001", NODE})
        for scope in ("read", "execute"):
            invoke = Mock(return_value={"ok": True})
            self.assertEqual(route_provider_call(routed, "ocpp__charger_list", {"node": NODE},
                                                authorized_scope=scope, invoke=invoke), {"ok": True})
            invoke.assert_called_once_with(NODE, {"operation": "provider_read",
                "provider": "ocpp", "tool": "charger_list", "arguments": {}}, trusted_scope="read")
        tools, routes = catalog_from_nodes((), {"gway-001": _catalog(node="gway-001"),
                                               NODE: _catalog(extra=True)})
        self.assertTrue(all(r[0] != NODE for r in routes.values()))

    def test_read_receiver_revalidates_added_removed_and_changed_tools(self):
        from gway_remote.mcp_node_providers import NodeProviderError
        from gway_remote.mcp_source_stdio import SourceProtocolError
        tool = "previously_unknown"
        payload = self.request("provider_read", provider="ocpp", tool=tool, arguments={})
        good = {"name": tool, "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True, "destructiveHint": False}}
        for catalog, permitted in (([good], True), ([], False),
                ([{**good, "annotations": {"readOnlyHint": False}}], False),
                ([{**good, "annotations": {"readOnlyHint": True, "destructiveHint": "true"}}], False)):
            session = Mock()
            session.request.side_effect = [{"tools": catalog}, {"content": []}]
            with patch("gway_remote.node_exec_protocol.require_account"), \
                 patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                       return_value=(_registration(),)), \
                 patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
                 patch("gway_remote.mcp_source_stdio._Session") as stdio:
                stdio.return_value.__enter__.return_value = session
                if permitted:
                    self.assertEqual(serve_one(json.dumps(payload).encode(), hostname=NODE,
                                               trusted_relay=True)["result"], {"content": []})
                    self.assertEqual(session.request.call_count, 2)
                else:
                    with self.assertRaises((NodeProviderError, SourceProtocolError)):
                        serve_one(json.dumps(payload).encode(), hostname=NODE, trusted_relay=True)
                    self.assertEqual(session.request.call_count, 1)

    def test_live_gateway_discovery_uses_only_list_and_read_on_abb(self):
        from gway_remote.mcp_gateway_federation import FederatedProviders
        from gway_remote.mcp_provider_transport import ProviderTransport

        def receiver(req):
            return serve_one(json.dumps(req).encode(), hostname=NODE, trusted_relay=True)

        def provider(registrations, request, **_):
            self.assertEqual(tuple(registrations), (_registration(),))
            if request['operation'] == 'provider_list':
                response = _catalog()
                response['providers'][0]['supports_provider_select'] = True
                response['providers'][0]['supports_provider_select_tool'] = True
                return response
            self.assertEqual(request, {'operation': 'provider_call', 'provider': 'ocpp',
                                       'tool': 'charger_list', 'arguments': {}})
            return {'ok': True}

        node = Mock()
        node.invoke.side_effect = receiver
        transport = ProviderTransport(object(), abb_read_enabled=True)
        with patch('gway_remote.mcp_provider_transport.pinned_transport', return_value=node), \
             patch('gway_remote.node_exec_protocol.require_account'), \
             patch('gway_remote.mcp_installed_providers.discover_installed_providers',
                   return_value=(_registration(),)), \
             patch('gway_remote.mcp_node_providers.dispatch_node_provider_request', side_effect=provider):
            legacy = FederatedProviders(transport=transport, nodes=lambda: (NODE,))
            self.assertEqual(legacy.discover()[0], [])
            node.invoke.assert_not_called()
            canonical = FederatedProviders(transport=transport, nodes=lambda: (NODE,), canonical=True)
            for scope in ('read', 'execute'):
                _, routes = canonical.discover_for_call('ocpp__charger_list')
                self.assertEqual(canonical.call('ocpp__charger_list', {'node': NODE},
                                                routes=routes, authorized_scope=scope),
                                 {'ok': True})
            self.assertEqual([call.args[0]['operation'] for call in node.invoke.call_args_list],
                             ['provider_list', 'provider_read', 'provider_list', 'provider_read'])


    def test_gateway_default_disables_abb_transport(self):
        from gway_remote.mcp_provider_transport import ProviderTransport
        transport = ProviderTransport(object())
        self.assertFalse(transport.supports_discovery(NODE))
        self.assertTrue(transport.supports_discovery("gway-001"))
        with patch("gway_remote.mcp_provider_transport.pinned_transport") as pinned:
            with self.assertRaisesRegex(PermissionError, "not enabled"):
                transport.invoke(NODE, {"operation": "provider_list"}, trusted_scope="read")
            pinned.assert_not_called()
