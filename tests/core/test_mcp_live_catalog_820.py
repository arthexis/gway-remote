"""One live validated stdio session for measured slow providers."""
from dataclasses import replace
import unittest
from unittest.mock import MagicMock, patch

from gway_remote.mcp_node_providers import NodeProviderError, provider_call
from tests.test_mcp_node_providers import REG, READ, WRITE


class LiveCatalogTests(unittest.TestCase):
    def setUp(self):
        self.reg = replace(REG, source_id="repo")
        self.session = MagicMock()
        self.session.request.side_effect = [
            {"tools": [READ, WRITE]}, {"content": []}]

    def call(self, tool, scope="read"):
        with patch("gway_remote.mcp_node_providers._node_registration",
                   side_effect=lambda r: r), patch(
                   "gway_remote.mcp_node_providers.list_source_tools") as old, patch(
                   "gway_remote.mcp_source_stdio._Session") as factory:
            factory.return_value.__enter__.return_value = self.session
            try:
                return provider_call([self.reg], provider="repo", tool=tool,
                                     arguments={}, authorized_scope=scope)
            finally:
                old.assert_not_called()
                factory.assert_called_once()

    def test_single_session_validates_and_invokes(self):
        self.assertEqual(self.call("customer_search"), {"content": []})
        self.session.initialize.assert_called_once()
        self.assertEqual([c.args[1] for c in self.session.request.call_args_list],
                         ["tools/list", "tools/call"])

    def test_write_scope_denied_before_call(self):
        with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
            self.call("customer_update")
        self.session.request.assert_called_once_with(2, "tools/list", {})

    def test_execute_scope_allows_declared_write(self):
        self.assertEqual(self.call("customer_update", "execute"), {"content": []})
        self.assertEqual(self.session.request.call_count, 2)

    def test_unknown_tool_not_invoked(self):
        with self.assertRaisesRegex(NodeProviderError, "tool_not_found"):
            self.call("unknown")
        self.session.request.assert_called_once_with(2, "tools/list", {})

    def test_duplicate_catalog_denied(self):
        self.session.request.side_effect = [{"tools": [READ, READ]}]
        with self.assertRaisesRegex(NodeProviderError, "invalid source tool declaration"):
            self.call("customer_search")
        self.session.request.assert_called_once_with(2, "tools/list", {})
