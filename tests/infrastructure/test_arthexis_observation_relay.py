"""Paired owner-bound refresh without AgentOps execution."""
import json
import unittest
from unittest.mock import Mock

from gway_remote import arthexis_observation_relay as relay
from gway_remote.mcp_gateway_federation import FederatedProviders

P = "a" * 24
TASK = "b" * 32
TAIL = "c" * 64
NAME = "arthexis__" + relay.TOOL
PLAN = "arthexis__" + relay.PLAN
SOURCE = "agentops__task_status"
ARGS = {"node": relay.NODE, "execution_id": 42}


def route(node, provider, tool, scope):
    value = (node, provider, tool, scope, True)
    return (*value, {node: value})


def result(value):
    return {"content": [{"type": "text", "text": json.dumps(value)}],
            "structuredContent": value, "isError": False}


class ObservationRelayTests(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.fed = FederatedProviders(transport=self.transport, nodes=lambda: (relay.NODE, relay.SOURCE))
        self.routes = {NAME: route(relay.NODE, "arthexis", relay.TOOL, "execute"),
                       PLAN: route(relay.NODE, "arthexis", relay.PLAN, "read")}
        self.source_routes = {SOURCE: route(relay.SOURCE, "agentops", "task_status", "read")}
        self.fed.discover_for_call = Mock(return_value=([], self.source_routes))
        self.plan = dict(execution_id=42, node=relay.SOURCE, task_id=TASK, expected_tail=TAIL,
                         repository="example/engine", operation="agentops.task_status", timeout_seconds=15)
        self.status = dict(task_id=TASK, compute_repository="example/engine", operation="compute",
                           state="running", stage="compute", updated_at=1.5, raw_log="private")
        self.transport.invoke_principal.side_effect = [result({"plan": self.plan}), result({"outcome": "recorded"})]
        self.transport.invoke.return_value = result(self.status)

    def call(self, args=ARGS, principal=P, read=P, scope="execute"):
        return self.fed.call(NAME, args, routes=self.routes, authorized_scope=scope,
                             verified_principal=principal, observation_read_principal=read)

    def test_exact_read_and_enriched_owner_append(self):
        self.call()
        self.transport.invoke.assert_called_once_with(
            relay.SOURCE, {"operation": "provider_read", "provider": "agentops", "tool": "task_status",
                           "arguments": {"task_id": TASK}}, trusted_scope="read")
        first, last = self.transport.invoke_principal.call_args_list
        self.assertEqual(first.kwargs["trusted_scope"], "read")
        self.assertEqual(last.kwargs["trusted_scope"], "execute")
        self.assertEqual(last.kwargs["verified_principal"], P)
        args = last.args[1]["arguments"]
        self.assertEqual(args["expected_tail"], TAIL)
        self.assertNotIn("raw_log", json.loads(args["receipt_json"])["status"])

    def test_public_forgery_and_scope_denied_before_reads(self):
        for args, read, scope in (({**ARGS, "receipt_json": "{}"}, P, "execute"),
                                   ({**ARGS, "task_id": TASK}, P, "execute"),
                                   (ARGS, "d"*24, "execute"), (ARGS, None, "execute"),
                                   (ARGS, P, "read")):
            with self.assertRaises(PermissionError):
                self.call(args, read=read, scope=scope)
        self.transport.invoke.assert_not_called()
        self.transport.invoke_principal.assert_not_called()

    def test_not_due_does_not_read(self):
        self.transport.invoke_principal.side_effect = [result({"plan": None})]
        self.assertEqual(self.call()["structuredContent"]["outcome"], "not_due")
        self.transport.invoke.assert_not_called()
        self.assertEqual(self.transport.invoke_principal.call_count, 1)

    def test_wrong_task_does_not_append(self):
        self.transport.invoke.return_value = result({**self.status, "task_id": "d"*32})
        with self.assertRaises(PermissionError):
            self.call()
        self.assertEqual(self.transport.invoke_principal.call_count, 1)

    def test_timeout_records_unavailable_without_retry(self):
        self.transport.invoke.side_effect = TimeoutError()
        self.call()
        self.assertEqual(self.transport.invoke.call_count, 1)
        args = self.transport.invoke_principal.call_args.args[1]["arguments"]
        receipt = json.loads(args["receipt_json"])
        self.assertEqual(receipt["availability"], "unreachable")
        self.assertIsNone(receipt["status"])


    def test_lifecycle_hint_requires_current_dual_admission(self):
        verifier = Mock()
        verifier.federated_principal.return_value = P
        credential = object()
        hint = {"execution_id": 42, "expected_tail": TAIL}
        reply = relay.refresh_hint(self.fed, self.routes, hint,
                                   verifier=verifier, credential=credential)
        self.assertEqual(reply["structuredContent"]["outcome"], "recorded")
        self.assertEqual(verifier.federated_principal.call_count, 2)
        verifier.federated_principal.assert_any_call(credential, scope="execute")
        verifier.federated_principal.assert_any_call(credential, scope="read")
        self.transport.invoke.assert_called_once()
        self.assertEqual(self.transport.invoke_principal.call_count, 2)

    def test_lifecycle_stale_hint_does_not_read_or_append(self):
        verifier = Mock()
        verifier.federated_principal.return_value = P
        reply = relay.refresh_hint(self.fed, self.routes,
                                   {"execution_id": 42, "expected_tail": "d"*64},
                                   verifier=verifier, credential=object())
        self.assertEqual(reply["structuredContent"]["outcome"], "stale_hint")
        self.transport.invoke.assert_not_called()
        self.assertEqual(self.transport.invoke_principal.call_count, 1)

    def test_lifecycle_denial_or_injected_identity_never_reaches_provider(self):
        verifier = Mock()
        hint = {"execution_id": 42, "expected_tail": TAIL}
        for invalid in (hint | {"principal": P}, hint | {"task_id": TASK},
                        hint | {"receipt_json": "{}"}, hint | {"execution_id": True}):
            with self.assertRaises(PermissionError):
                relay.refresh_hint(self.fed, self.routes, invalid,
                                   verifier=verifier, credential=object())
        verifier.federated_principal.assert_not_called()
        verifier.federated_principal.side_effect = PermissionError("expired")
        with self.assertRaises(PermissionError):
            relay.refresh_hint(self.fed, self.routes, hint,
                               verifier=verifier, credential=object())
        verifier.federated_principal.side_effect = [P, "d"*24]
        with self.assertRaises(PermissionError):
            relay.refresh_hint(self.fed, self.routes, hint,
                               verifier=verifier, credential=object())
        self.transport.invoke.assert_not_called()
        self.transport.invoke_principal.assert_not_called()

    def test_lifecycle_terminal_plan_does_not_repeat_read(self):
        verifier = Mock()
        verifier.federated_principal.return_value = P
        self.transport.invoke_principal.side_effect = [result({"plan": None})]
        reply = relay.refresh_hint(self.fed, self.routes,
                                   {"execution_id": 42, "expected_tail": TAIL},
                                   verifier=verifier, credential=object())
        self.assertEqual(reply["structuredContent"]["outcome"], "not_due")
        self.transport.invoke.assert_not_called()
        self.assertEqual(self.transport.invoke_principal.call_count, 1)
