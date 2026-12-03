"""Bound selective compatibility fallback to the existing two read attempts."""
import subprocess
import unittest
from unittest.mock import Mock

from gway_remote.mcp_gateway_federation import FederatedProviders
from tests.core.test_federation_discovery_817 import reply


class BoundedSelectiveFallbackTests(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.node = "gway-001"
        self.full = reply(self.node)
        self.full["providers"][0]["supports_provider_select"] = True
        self.transport.invoke.return_value = self.full
        self.fed = FederatedProviders(transport=self.transport,
            nodes=lambda: (self.node,), canonical=True)
        self.fed.discover()
        self.transport.invoke.reset_mock()

    def operations(self):
        return [c.args[1]["operation"] for c in self.transport.invoke.call_args_list]

    def test_timeout_never_triggers_extra_full_scan(self):
        self.transport.invoke.side_effect = [TimeoutError(), TimeoutError()]
        _, routes = self.fed.discover_for_call("agentops__status")
        self.assertEqual(self.operations(), ["provider_select", "provider_select"])
        self.assertEqual(routes.health[self.node]["state"], "unavailable")
        self.assertTrue(routes.temporarily_unavailable("agentops__status", {"node": self.node}))
        self.assertNotIn("agentops__status", routes)

    def test_old_receiver_falls_back_once_and_forgets_hint(self):
        old = reply(self.node)
        self.transport.invoke.side_effect = [subprocess.CalledProcessError(2, "ssh"), old]
        _, routes = self.fed.discover_for_call("agentops__status")
        self.assertEqual(self.operations(), ["provider_select", "provider_list"])
        self.assertTrue(routes.health[self.node]["selection_fallback"])
        self.assertEqual(routes["agentops__status"][3], "read")
        self.transport.invoke.reset_mock()
        self.transport.invoke.side_effect = None
        self.transport.invoke.return_value = old
        self.fed.discover_for_call("agentops__status")
        self.assertEqual(self.operations(), ["provider_list"])

    def test_permission_denial_never_falls_back(self):
        self.transport.invoke.side_effect = PermissionError()
        _, routes = self.fed.discover_for_call("agentops__status")
        self.assertEqual(self.operations(), ["provider_select"])
        self.assertEqual(routes.health[self.node]["state"], "denied")
        self.assertNotIn("agentops__status", routes)

    def test_rollback_fallback_failure_has_no_third_attempt(self):
        self.transport.invoke.side_effect = [subprocess.CalledProcessError(2, "ssh"), TimeoutError()]
        _, routes = self.fed.discover_for_call("agentops__status")
        self.assertEqual(self.operations(), ["provider_select", "provider_list"])
        self.assertEqual(routes.health[self.node]["state"], "unavailable")
