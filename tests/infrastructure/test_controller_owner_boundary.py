"""Controller diagnostics must use the existing verified-owner transport."""
import unittest
from unittest.mock import Mock
from gway_remote.mcp_principal_admission import owner_bound
from gway_remote.mcp_federated_catalog import route_provider_call
from gway_remote.mcp_node_providers import provider_call, NodeProviderError
from gway_remote.mcp_owner_bound_wire import make_payload

class ControllerOwnerBoundaryTests(unittest.TestCase):
    def test_controller_uses_only_owner_transport(self):
        self.assertTrue(owner_bound("ocpp_controller"))
        name="ocpp_controller__diagnostic_history"
        routes={name:("gway-001","ocpp_controller","diagnostic_history","read",True)}
        legacy=Mock()
        bound=Mock(return_value={"ok":True})
        args={"source_id":"lab","charger_id":"CP1"}
        def call(arguments,**kw):
            return route_provider_call(routes,name,arguments,authorized_scope="read",invoke=legacy,**kw)
        with self.assertRaises(PermissionError):
            call(args,invoke_principal=bound)
        with self.assertRaises(PermissionError):
            call({**args,"principal":"b"*24},verified_principal="a"*24,invoke_principal=bound)
        self.assertEqual(call(args,verified_principal="a"*24,invoke_principal=bound),{"ok":True})
        bound.assert_called_once_with("gway-001",{"provider":"ocpp_controller",
            "tool":"diagnostic_history","arguments":args},trusted_scope="read",verified_principal="a"*24)
        legacy.assert_not_called()
        payload=make_payload("gway-001",{"provider":"ocpp_controller","tool":"diagnostic_history",
            "arguments":args},"read","a"*24,"c"*32,now=1000)
        self.assertEqual(payload["operation"],"provider_owner_read")
        self.assertEqual(payload["principal"],"a"*24)
        self.assertNotIn("principal",payload["arguments"])

    def test_legacy_receiver_rejects_controller_even_with_execute_scope(self):
        for scope in ("read","execute"):
            with self.assertRaisesRegex(NodeProviderError,"principal_bound_transport_required"):
                provider_call([],provider="ocpp_controller",tool="diagnostic_history",
                              arguments={},authorized_scope=scope)
