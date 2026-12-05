"""The one-trip paths keep the node's live catalog and scope gate."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote.mcp_federated_catalog import FederationError
from gway_remote.mcp_gateway_federation import FederatedProviders
from gway_remote.mcp_node_providers import NodeProviderError
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_protocol import serve_one

NODE = "gway-001"
ROUTES = (
    ("repo__github_workflow_status", "repo", {"repository": "arthexis/gway-remote", "run_id": 55}),
    ("repo__github_commit_checks", "repo", {"repository": "arthexis/gway-remote", "sha": "a" * 40}),
    ("repo__context", "repo", {"repository": "arthexis/gway-remote", "number": 928, "include_workflow_jobs": False}),
    ("repo__github_workflow_runs", "repo", {"repository": "arthexis/gway-remote", "limit": 5, "page": 1, "workflow_id": 379902233, "event": "pull_request"}),
    ("repo__github_branch_effective_rules", "repo", {"repository": "arthexis/gway-remote", "branch": "main"}),
    ("odoo__crm_opportunity_search", "odoo", {"limit": 3, "offset": 0, "query": "synthetic"}),
    ("agentops__issues", "agentops", {}),
    ("agentops__assignment_candidates", "agentops", {"limit": 25, "cursor": "next-page"}),
    ("android__release_status", "android", {}),
    ("odoo__crm_stage_list", "odoo", {"limit": 3, "offset": 0}),
    ("odoo__quotation_search", "odoo", {"query": "Porsche", "limit": 1}),
)
RESULT = {"content": [{"type": "text", "text": "[]"}]}


class BoundedReadTests(unittest.TestCase):
    def exchange(self, name, provider, args, *, annotation=True, available=True):
        short_name = name.split("__", 1)[1]
        declaration = {"name": short_name, "description": "Fixture",
                       "inputSchema": {"type": "object"},
                       "annotations": {"readOnlyHint": annotation}}
        reg = SourceRegistration(source_id=provider, revision="a" * 40,
                                 executable="/usr/bin/python3", argv=("/usr/bin/python3",),
                                 run_as="arthe", enabled=True)
        seen, events = [], []

        class Session:
            def __init__(self, *_a, **_k):
                events.append("spawn")

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                pass

            def initialize(self):
                events.append("initialize")

            def request(self, _, method, params):
                events.append(method)
                if method == "tools/list":
                    return {"tools": [declaration] if available else []}
                self.assert_request(params)
                return RESULT

            @staticmethod
            def assert_request(params):
                if params != {"name": short_name, "arguments": args}:
                    raise AssertionError("provider arguments changed")

        class Transport:
            node = SimpleNamespace(node=NODE)

            def invoke(self, n, request, *, trusted_scope):
                seen.append((n, request, trusted_scope))
                envelope = {**request, "node": n, "request_id": "a" * 32}
                return serve_one(json.dumps(envelope).encode(), hostname=n)["result"]

        fed = FederatedProviders(transport=Transport(), nodes=lambda: (NODE,), canonical=True)
        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[reg]),
              patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r),
              patch("gway_remote.mcp_source_stdio._Session", Session)):
            try:
                output = fed.direct_bounded_read(name, {"node": NODE, **args})
            except NodeProviderError as exc:
                output = exc
        return output, seen, events

    def test_preserves_exact_read_contract_and_one_fresh_catalog(self):
        for name, provider, args in ROUTES:
            with self.subTest(name=name):
                result, seen, events = self.exchange(name, provider, args)
                self.assertEqual(result, RESULT)
                self.assertEqual(seen, [(NODE, {"operation": "provider_read",
                    "provider": provider, "tool": name.split("__", 1)[1], "arguments": args}, "read")])
                self.assertEqual(events, ["spawn", "initialize", "tools/list", "tools/call"])

    def test_changed_or_missing_declaration_fails_without_retry(self):
        for name, provider, args in ROUTES:
            for opts in ({"annotation": False}, {"available": False}):
                with self.subTest(name=name, opts=opts):
                    result, seen, events = self.exchange(name, provider, args, **opts)
                    self.assertIsInstance(result, NodeProviderError)
                    self.assertEqual(len(seen), 1)
                    self.assertNotIn("tools/call", events)

    def test_unsafe_shapes_other_nodes_and_principal_routes_do_not_enter(self):
        transport = SimpleNamespace(invoke=lambda *_a, **_k: self.fail("unexpected dispatch"))
        fed = FederatedProviders(transport=transport, nodes=lambda: (NODE,), canonical=True)
        for name, _, args in ROUTES:
            for n, a in ((name, args), (name, {**args, "node": "gway-004"}),
                         (name, {**args, "node": NODE, "principal": "forged"}),
                         ("gway_001_" + name, {**args, "node": NODE})):
                with self.subTest(name=n, args=a):
                    self.assertIsNone(fed.bounded_read_provider(n, a))
            with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
                self.assertIsNone(fed.bounded_read_provider(name, {"node": NODE, **args}))
            absent = FederatedProviders(transport=transport, nodes=lambda: ("gway-004",), canonical=True)
            with self.assertRaises(FederationError):
                absent.direct_bounded_read(name, {"node": NODE, **args})
        for name, args in (("odoo__quotation_create", {"query": "Porsche"}),
                           ("repo__github_workflow_dispatch", {"run_id": 55}),
                           ("repo__context", {"repository": "owner/repo", "number": 1, "include_workflow_jobs": "false"}),
                           ("repo__github_workflow_runs", {"repository": "owner/repo", "status": {}, "limit": 2}),
                           ("repo__github_workflow_runs", {"workflow_id": 1}),
                           ("repo__github_branch_effective_rules", {"repository": "owner/repo", "branch": "../main"}),
                           ("odoo__crm_opportunity_search", {"partner_id": True}),
                           ("odoo__crm_opportunity_search", {"porsche_ticket": "NaN"}),
                           ("android__release_status", {"path": "/tmp/untrusted"}),
                           ("agentops__assignment_candidates", {"limit": True}),
                           ("agentops__assignment_candidates", {"cursor": "bad/cursor"}),
                           ("agentops__assignment_candidates", {"limit": 51}),
                           ("repo__github_workflow_status", {"repository": "owner/repo", "run_id": True}),
                           ("repo__github_commit_checks", {"repository": "owner/repo", "sha": "main"}),
                           ("odoo__quotation_search", {"query": "Porsche\n", "limit": 1})):
            self.assertIsNone(fed.bounded_read_provider(name, {"node": NODE, **args}))
