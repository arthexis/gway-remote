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
                return provider_call([self.reg], provider=self.reg.source_id, tool=tool,
                                     arguments={}, authorized_scope=scope)
            finally:
                old.assert_not_called()
                factory.assert_called_once()

    def test_combined_repo_context_has_a_bounded_read_only_deadline(self):
        reg = replace(REG, source_id="repo")
        for tool, scope, expected in (("context", "read", 18), ("context", "execute", None),
                                      ("github_workflow_runs", "read", None)):
            with self.subTest(tool=tool, scope=scope), \
                 patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
                 patch("gway_remote.mcp_node_providers.call_source_tool", return_value={}) as invoke:
                provider_call([reg], provider="repo", tool=tool, arguments={},
                              authorized_scope=scope)
                self.assertEqual(invoke.call_args.kwargs.get("timeout"), expected)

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


class OdooLiveCatalogTests(LiveCatalogTests):
    def setUp(self):
        super().setUp()
        self.reg = REG

    def test_write_scope_denied_before_call(self):
        with patch("gway_remote.mcp_node_providers._node_registration",
                   side_effect=lambda r: r), patch(
                   "gway_remote.mcp_node_providers.list_source_tools", return_value=[READ, WRITE]):
            with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
                provider_call([REG], provider="odoo", tool="customer_update",
                              arguments={}, authorized_scope="read")

    def test_execute_scope_allows_declared_write(self):
        with patch("gway_remote.mcp_node_providers._node_registration",
                   side_effect=lambda r: r), patch(
                   "gway_remote.mcp_node_providers.list_source_tools", return_value=[READ, WRITE]), patch(
                   "gway_remote.mcp_node_providers.call_source_tool",
                   return_value={"content": []}) as invoke:
            provider_call([REG], provider="odoo", tool="customer_update",
                          arguments={}, authorized_scope="execute")
        self.assertNotIn("live_catalog", invoke.call_args.kwargs)

    def test_unknown_tool_not_invoked(self):
        with self.assertRaisesRegex(NodeProviderError, "tool_not_found"):
            self.call("purchase_order_get")
        self.session.request.assert_called_once_with(2, "tools/list", {"gway_requested_tool": "purchase_order_get"})

    def test_read_tool_reclassified_as_write_is_denied(self):
        self.session.request.side_effect = [{"tools": [
            {**READ, "annotations": {"readOnlyHint": False}}]}]
        with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
            self.call("customer_search")
        self.session.request.assert_called_once_with(2, "tools/list", {"gway_requested_tool": "customer_search"})

    def test_duplicate_catalog_denied(self):
        self.session.request.side_effect = [{"tools": [READ, READ]}]
        with self.assertRaisesRegex(NodeProviderError, "invalid source tool declaration"):
            self.call("customer_search")
        self.session.request.assert_called_once_with(2, "tools/list",
                                                     {"gway_requested_tool": "customer_search"})


class AgentOpsStatusLiveCatalogTests(unittest.TestCase):
    def setUp(self):
        self.reg = replace(REG, source_id="agentops")
        self.status = {**READ, "name": "status"}
        self.trace = "a" * 32

    def test_status_read_uses_one_validated_session_and_trace(self):
        session = MagicMock()
        session.request.side_effect = [{"tools": [self.status]}, {"content": []}]
        with patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
             patch("gway_remote.mcp_node_providers.list_source_tools") as old, \
             patch("gway_remote.mcp_source_stdio._Session") as factory:
            factory.return_value.__enter__.return_value = session
            self.assertEqual(provider_call([self.reg], provider="agentops", tool="status",
                             arguments={}, authorized_scope="read", invocation_id=self.trace),
                             {"content": []})
            old.assert_not_called()
            factory.assert_called_once()
            session.initialize.assert_called_once()
            self.assertEqual([c.args[1] for c in session.request.call_args_list],
                             ["tools/list", "tools/call"])
            self.assertEqual(session.request.call_args.args[0], self.trace)

    def test_status_reclassified_as_write_is_denied(self):
        session = MagicMock()
        session.request.return_value = {"tools": [{**self.status, "annotations": {"readOnlyHint": False}}]}
        with patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
             patch("gway_remote.mcp_node_providers.list_source_tools") as old, \
             patch("gway_remote.mcp_source_stdio._Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
                provider_call([self.reg], provider="agentops", tool="status",
                              arguments={}, authorized_scope="read")
            old.assert_not_called()
            session.request.assert_called_once_with(2, "tools/list", {})

    def test_other_tools_and_execute_scope_retain_old_path(self):
        for name, scope in (("status", "execute"), ("issues", "execute"),
                            ("task_status", "read"), ("submit", "execute")):
            with self.subTest(name=name, scope=scope), \
                 patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
                 patch("gway_remote.mcp_node_providers.list_source_tools",
                       return_value=[{**READ, "name": name}]) as old, \
                 patch("gway_remote.mcp_node_providers.call_source_tool", return_value={"content": []}) as invoke:
                provider_call([self.reg], provider="agentops", tool=name,
                              arguments={}, authorized_scope=scope)
                old.assert_called_once()
                self.assertNotIn("live_catalog", invoke.call_args.kwargs)
