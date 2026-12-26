from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from gway_remote import agentops_status_channel as sc
from gway_remote.mcp_gateway_federation import FederatedProviders


def _repo_registration(revision="ccbc9ef7f95b2c1f0177f5175f1cbefc0d72e820", *, executable=None):
    from gway_remote.mcp_source_registry import SourceRegistration

    if executable is None:
        executable = str(Path.home() / ".local/share/gway-repo/releases" /
                         revision / "bin/gway-repo-mcp")
    return SourceRegistration("repo", revision, executable, (executable,), "arthe", True)


class WireModeTests(unittest.TestCase):
    def test_repo_operations_have_independent_v3_flags(self):
        self.assertEqual(sc.repo_reads_enabled({}), frozenset())
        env = {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}
        for op, flag in sc.REPO_FLAGS.items():
            self.assertEqual(sc.repo_reads_enabled({**env, flag: "1"}), {op})
            with self.assertRaises(ValueError):
                sc.repo_reads_enabled({flag: "1"})

    def test_all_known_https_operations_fit_in_one_offer(self):
        from gway_remote.mcp_https_read_contract import poll_offers

        offers = (sc.TASK_READS | sc.REPO_READS | sc.LEDGER_PAGES |
                  {sc.TASK_CANCEL, sc.SCHEDULED_GET, sc.RECURRING_GET, sc.WORKSPACE_STATUS,
                   sc.TASK_LIST, sc.DAILY_HEALTH_STATUS, sc.OBSERVE_SUMMARY})
        self.assertEqual(len(offers), 24)
        self.assertEqual(poll_offers(sorted(offers), task_reads=True, task_cancel=True,
                                    scheduled_get=True, recurring_get=True, repo_reads=sc.REPO_READS,
                                    workspace_status=True, task_list=True, ledger_pages=sc.LEDGER_PAGES,
                                    daily_health=True, observe_summary=True), offers)

    def test_repo_prs_offer_requires_current_reviewed_registration(self):
        with patch("gway_remote.mcp_installed_providers.discover_installed_providers") as discover:
            reviewed = _repo_registration()
            legacy = _repo_registration("32a5aee13d02943a893a099cfe895dcea5f60f2f")
            mismatched = _repo_registration(executable=legacy.executable)
            for registry, expected in (((), False), ((legacy,), False),
                                       ((mismatched,), False), ((reviewed, reviewed), False),
                                       ((reviewed,), True), ((legacy,), False)):
                discover.return_value = registry
                with self.subTest(registry=registry):
                    self.assertIs(sc._repo_prs_available(), expected)
            discover.side_effect = PermissionError("untrusted registry")
            self.assertFalse(sc._repo_prs_available())

    def test_repo_prs_dispatch_checks_same_live_registry_and_leaves_ssh_unchanged(self):
        from gway_remote.node_exec_protocol import serve_one
        from gway_remote.mcp_https_read_contract import read_request

        args = {"repository": "arthexis/gway-remote", "number": 981}
        rid = "c" * 32
        reviewed = (_repo_registration(),)
        legacy = (_repo_registration("32a5aee13d02943a893a099cfe895dcea5f60f2f"),)
        result = {"content": [{"type": "text", "text": "synthetic"}]}
        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.node_exec_protocol.socket.gethostname", return_value="gway-001"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers") as discover,
              patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                    return_value=result) as dispatch):
            discover.return_value = reviewed
            self.assertTrue(sc._repo_prs_available())
            # The release changes after it was offered, before dispatch.
            discover.return_value = legacy
            with self.assertRaisesRegex(PermissionError, "reviewed repo prs release unavailable"):
                sc._run_https_read(sc.REPO_PRS, args, rid)
            dispatch.assert_not_called()
            discover.return_value = ()
            with self.assertRaises(PermissionError):
                sc._run_https_read(sc.REPO_PRS, args, rid)
            dispatch.assert_not_called()
            # Ordinary SSH uses the original verb and no HTTPS-only pin.
            discover.return_value = legacy
            raw = json.dumps({"node": "gway-001", "request_id": rid,
                              **read_request(sc.REPO_PRS, args)}).encode()
            self.assertEqual(serve_one(raw, trusted_relay=True)["result"], result)
            self.assertIs(dispatch.call_args.args[0], legacy)
            dispatch.reset_mock()
            discover.return_value = reviewed
            self.assertEqual(sc._run_https_read(sc.REPO_PRS, args, rid), result)
            self.assertIs(dispatch.call_args.args[0], reviewed)
            self.assertEqual(dispatch.call_args.kwargs["trusted_scope"], "read")

    def test_repo_prs_evidence_rejects_wrong_issue_counts_and_mcp_error(self):
        from gway_remote.mcp_https_read_contract import repo_prs_evidence

        args = {"repository": "arthexis/GWay-Remote", "number": 981}
        payload = {"repository": "arthexis/gway-remote", "issue": 981,
                   "kind": "issue_pull_requests",
                   "summary": {"pull_requests": 0, "events_scanned": 2, "timeline_truncated": False},
                   "pull_requests": [], "pull_requests_truncated": False}

        def envelope(value, error=False):
            return {"content": [{"type": "text", "text": json.dumps(value)}], "isError": error}

        self.assertTrue(repo_prs_evidence(envelope(payload), args))
        self.assertTrue(repo_prs_evidence(envelope({
            **payload, "summary": {"pull_requests": 21, "events_scanned": 300, "timeline_truncated": True},
            "pull_requests": [{"repository": "arthexis/gway-remote", "number": n}
                              for n in range(1, 21)], "pull_requests_truncated": True,
        }), args))
        for changed in ({"issue": 982}, {"repository": "other/gway-remote"},
                        {"pull_requests_truncated": 0}, {"pull_requests": [{}]},
                        {"summary": {**payload["summary"], "events_scanned": 301}}):
            self.assertFalse(repo_prs_evidence(envelope({**payload, **changed}), args))
        self.assertFalse(repo_prs_evidence(envelope(payload, error=True), args))
        linked = {**payload, "summary": {**payload["summary"], "pull_requests": 2}}
        first = {"repository": "arthexis/gway-remote", "number": 17}
        valid = {"repository": "arthexis/gway-box", "number": 17}
        self.assertTrue(repo_prs_evidence(envelope({**linked, "pull_requests": [first, valid]}), args))
        for invalid in ({}, {**first, "number": True}, {**first, "number": -1},
                        {**first, "repository": "arthexis/.."},
                        {**first, "repository": "Arthexis/GWay-Remote"}):
            with self.subTest(invalid=invalid):
                self.assertFalse(repo_prs_evidence(
                    envelope({**linked, "pull_requests": [first, invalid]}), args))

    def test_ledger_pages_have_separate_flags_and_require_v3(self):
        self.assertEqual(sc.ledger_pages_enabled({}), frozenset())
        env = {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}
        for operation, flag in sc.LEDGER_FLAGS.items():
            self.assertEqual(sc.ledger_pages_enabled({**env, flag: "1"}), {operation})
            with self.assertRaises(ValueError):
                sc.ledger_pages_enabled({flag: "1"})

    def test_daily_health_opt_in_requires_v3(self):
        env = {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}
        self.assertFalse(sc.daily_health_enabled(env))
        self.assertTrue(sc.daily_health_enabled({**env, sc.DAILY_HEALTH_FLAG: "1"}))
        for invalid in ({sc.DAILY_HEALTH_FLAG: "1"}, {**env, sc.DAILY_HEALTH_FLAG: "2"}):
            with self.assertRaises(ValueError):
                sc.daily_health_enabled(invalid)

    def test_independent_page_flag_preserves_v1_and_v2(self):
        self.assertEqual(sc.wire_version({}), 1)
        self.assertEqual(sc.wire_version({sc.EXTENDED_FLAG: "1"}), 2)
        self.assertEqual(sc.wire_version({sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}), 3)
        for env in ({sc.EXTENDED_FLAG: "2"}, {sc.PAGE_FLAG: "1"},
                    {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "2"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                sc.wire_version(env)


    def test_task_flag_is_independent_and_requires_v3(self):
        pages = {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}
        self.assertFalse(sc.task_reads_enabled(pages))
        self.assertTrue(sc.task_reads_enabled({**pages, sc.TASK_FLAG: "1"}))
        for env in ({sc.TASK_FLAG: "1"}, {**pages, sc.TASK_FLAG: "2"}):
            with self.assertRaises(ValueError):
                sc.task_reads_enabled(env)

    def test_schedule_flag_is_independent_and_requires_v3(self):
        env = {sc.EXTENDED_FLAG: "1", sc.PAGE_FLAG: "1"}
        self.assertFalse(sc.scheduled_get_enabled(env))
        self.assertTrue(sc.scheduled_get_enabled({**env, sc.SCHEDULE_FLAG: "1"}))
        for invalid in ({sc.SCHEDULE_FLAG: "1"}, {**env, sc.SCHEDULE_FLAG: "2"}):
            with self.assertRaises(ValueError):
                sc.scheduled_get_enabled(invalid)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.ssh = Mock()
        self.fed = FederatedProviders(transport=self.ssh, nodes=lambda: ("gway-001",), canonical=True)
        self.fed.agentops_status_channel = Mock()

    def test_only_explicit_canonical_status_eligible(self):
        for name, args in [
            ("agentops__status", {}),
            ("agentops__status", {"node": "gway-004"}),
            ("agentops__status", {"node": "gway-001", "query": "x"}),
            ("agentops__submit", {"node": "gway-001"}),
        ]:
            self.assertFalse(self.fed.can_direct_agentops_status(name, args))
        self.assertTrue(self.fed.can_direct_agentops_status("agentops__status", {"node": "gway-001"}))

    def test_exact_repo_operations_retain_read_scope_and_prehandoff_fallback_only(self):
        channel = self.fed.agentops_status_channel
        channel.extended_reads = True
        repository = "arthexis/gway-remote"
        cases = (
            ("repo__github_commit_checks", sc.COMMIT_CHECKS, {"repository": repository, "sha": "a" * 40}),
            ("repo__github_branch_effective_rules", sc.BRANCH_RULES, {"repository": repository, "branch": "main"}),
            ("repo__github_workflow_runs", sc.WORKFLOW_RUNS,
                {"repository": repository, "workflow_id": 12, "page": 2, "limit": 4}),
        )
        for name, operation, args in cases:
            pinned = {"node": "gway-001", **args}
            self.assertIsNone(self.fed.bounded_read_provider(name, args))
            self.assertIsNone(self.fed.bounded_read_provider(name, {**pinned, "node": "gway-004"}))
            with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
                self.assertIsNone(self.fed.bounded_read_provider(name, pinned))
            channel.call.side_effect = sc.NotDispatched
            self.fed.direct_bounded_read(name, pinned)
            channel.call.assert_called_with(operation, args)
            self.ssh.invoke.assert_called_once_with("gway-001", {
                "operation": "provider_read", "provider": "repo", "tool": name.split("__")[1],
                "arguments": args,
            }, trusted_scope="read")
            self.ssh.invoke.reset_mock()
            channel.call.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                self.fed.direct_bounded_read(name, pinned)
            self.ssh.invoke.assert_not_called()
        for bad in ({"limit": True}, {"limit": 21}, {"page": 51}, {"workflow_id": 0},
                    {"status": "anything"}, {"event": "a?b"}, {"command": "false"}):
            with self.assertRaises(ValueError):
                sc.read_request(sc.WORKFLOW_RUNS, {"repository": repository, **bad})
        with self.assertRaises(ValueError):
            sc.read_request(sc.COMMIT_CHECKS, {"repository": "../test", "sha": "a" * 40})
        for branch in (None, 1, "/main", "../main", "heads/../../main", "main?x=1", "x" * 201):
            with self.assertRaises(ValueError):
                sc.read_request(sc.BRANCH_RULES, {"repository": repository, "branch": branch})
        with self.assertRaises(ValueError):
            sc.read_request(sc.BRANCH_RULES, {"repository": repository, "branch": "main", "scope": "execute"})

    def test_disabled_and_not_dispatched_use_exact_ssh_read(self):
        self.fed.agentops_status_channel.call.side_effect = sc.NotDispatched
        self.fed.direct_agentops_status()
        self.fed.agentops_status_channel = None
        self.fed.direct_agentops_status()
        self.assertEqual(self.ssh.invoke.call_count, 2)
        self.ssh.invoke.assert_called_with("gway-001", {
            "operation": "provider_read", "provider": "agentops",
            "tool": "status", "arguments": {},
        }, trusted_scope="read")

    def test_delivered_or_rejected_request_is_not_replayed_by_ssh(self):
        for error in (TimeoutError, RuntimeError, ValueError, PermissionError):
            self.fed.agentops_status_channel.call.side_effect = error
            with self.assertRaises(error):
                self.fed.direct_agentops_status()
        self.ssh.invoke.assert_not_called()

    def test_node_removed_or_principal_bound_never_uses_channel(self):
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            with self.assertRaises(PermissionError):
                self.fed.direct_agentops_status()
        self.fed.nodes = lambda: ()
        with self.assertRaises(ValueError):
            self.fed.direct_agentops_status()
        self.fed.agentops_status_channel.call.assert_not_called()
        self.ssh.invoke.assert_not_called()

    def test_listener_is_off_by_default_and_rejects_unenrolled_node(self):
        self.assertIsNone(sc.start_listener(self.fed, {}))
        self.fed.nodes = lambda: ()
        with self.assertRaises(ValueError):
            sc.start_listener(self.fed, {"GWAY_AGENTOPS_STATUS_CHANNEL": "1"})

    def test_production_peer_requires_the_live_private_wireguard_route(self):
        fixture = {
            ("-details", "link", "show", "dev", "gway"): [
                {"flags": ["UP"], "linkinfo": {"info_kind": "wireguard"}}],
            ("-4", "addr", "show", "dev", "gway"): [
                {"addr_info": [{"family": "inet", "local": "10.8.0.1"}]}],
            ("-4", "route", "get", "10.8.0.2"): [
                {"dev": "gway", "prefsrc": "10.8.0.1"}],
        }
        self.assertEqual(sc.private_wireguard_pair("10.8.0.1", "10.8.0.2",
                         inspect=lambda *args: fixture[args]), "10.8.0.2")
        for local, peer in (("192.0.2.1", "10.8.0.2"), ("10.8.0.1", "8.8.8.8"),
                            ("10.8.0.1", "10.8.0.1"), ("10.8.0.1", "")):
            with self.subTest(local=local, peer=peer), self.assertRaises(ValueError):
                sc.private_wireguard_pair(local, peer, inspect=lambda *args: fixture[args])
        fixture[("-4", "route", "get", "10.8.0.2")][0]["dev"] = "eth0"
        with self.assertRaises(ValueError):
            sc.private_wireguard_pair("10.8.0.1", "10.8.0.2", inspect=lambda *args: fixture[args])

    def test_extended_reads_pre_dispatch_fallback_and_no_later_replay(self):
        from gway_remote.mcp_https_read_contract import ANDROID, GITHUB
        channel = self.fed.agentops_status_channel
        repo = {"node": "gway-001", "repository": "arthexis/gway-remote", "run_id": 5}
        channel.extended_reads = True
        channel.call.side_effect = sc.NotDispatched
        self.fed.direct_android_status()
        channel.call.assert_called_with(ANDROID, {})
        self.fed.direct_bounded_read("repo__github_workflow_status", repo)
        channel.call.assert_called_with(GITHUB, {"repository": "arthexis/gway-remote", "run_id": 5})
        self.assertEqual(self.ssh.invoke.call_count, 2)
        self.ssh.invoke.reset_mock()
        channel.call.side_effect = TimeoutError
        for call in (self.fed.direct_android_status,
                     lambda: self.fed.direct_bounded_read("repo__github_workflow_status", repo)):
            with self.assertRaises(TimeoutError):
                call()
        self.ssh.invoke.assert_not_called()

    def task_status_call(self, args, scope="read", node="gway-001", declared="read"):
        name = "agentops__task_status"
        route = (node, "agentops", "task_status", declared, True)
        return self.fed.call(name, args, authorized_scope=scope,
                             routes={name: (*route, {node: route})})

    def test_task_status_keeps_discovered_contract_and_only_falls_back_before_handoff(self):
        from gway_remote.mcp_https_read_contract import TASK_STATUS
        channel = self.fed.agentops_status_channel
        channel.task_reads = True
        args = {"task_id": "a" * 32}
        call = lambda: self.task_status_call({"node": "gway-001", **args})
        synthetic = {"ok": True, "receipt": {"state": "finished", "target": "fixture"}}
        channel.call.return_value = synthetic
        self.assertIs(call(), synthetic)
        channel.call.assert_called_once_with(TASK_STATUS, args)
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call()
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call()
        self.ssh.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_read", "provider": "agentops",
            "tool": "task_status", "arguments": args,
        }, trusted_scope="read")

    def test_schedule_get_preserves_admission_and_replays_only_before_handoff(self):
        from gway_remote.mcp_https_read_contract import SCHEDULED_GET
        channel = self.fed.agentops_status_channel
        name = "agentops__scheduled_get"
        node = "gway-001"
        args = {"schedule_id": "a" * 64}
        read_route = (node, "agentops", "scheduled_get", "read", True)

        def invoke(route=read_route, scope="read", params=None):
            return self.fed.call(name, {"node": node, **args} if params is None else params,
                                 routes={name: (*route, {node: route})}, authorized_scope=scope)

        channel.scheduled_get = False
        invoke()
        channel.call.assert_not_called()
        self.ssh.invoke.reset_mock()
        channel.scheduled_get = True
        for scope in ("read", "execute"):
            invoke(scope=scope)
            channel.call.assert_called_with(SCHEDULED_GET, args)
        self.ssh.invoke.assert_not_called()
        channel.call.reset_mock()
        for malformed in (args, {"node": node, "schedule_id": "A" * 64},
                          {"node": node, "schedule_id": "a" * 32}):
            invoke(params=malformed)
        channel.call.assert_not_called()
        with self.assertRaises(PermissionError):
            invoke(route=(node, "agentops", "scheduled_get", "execute", True))
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            self.assertFalse(self.fed._exact_https_read(
                name, {"node": node, **args}, {name: (*read_route, {node: read_route})},
                "scheduled_get", SCHEDULED_GET, "scheduled_get"))
        self.ssh.invoke.reset_mock()
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            invoke()
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        invoke(scope="execute")
        self.ssh.invoke.assert_called_once_with(node, {
            "operation": "provider_call", "provider": "agentops",
            "tool": "scheduled_get", "arguments": args,
        }, trusted_scope="execute")

    def test_task_status_never_widens_scope_or_changes_legacy_calls(self):
        channel = self.fed.agentops_status_channel
        task = {"task_id": "a" * 32}
        for enabled, args, scope, node in (
            (False, {"node": "gway-001", **task}, "read", "gway-001"),
            (True, task, "read", "gway-001"),
            (True, {"node": "gway-005", **task}, "read", "gway-005"),
            (True, {"node": "gway-001", "task_id": "A" * 32}, "read", "gway-001"),
            (True, {"node": "gway-001", "task_id": "a" * 32, "scope": "read"}, "read", "gway-001"),
        ):
            with self.subTest(enabled=enabled, args=args, scope=scope, node=node):
                channel.task_reads = enabled
                self.ssh.invoke.reset_mock()
                self.task_status_call(args, scope, node)
                self.ssh.invoke.assert_called_once()
        with self.assertRaises(PermissionError):
            self.task_status_call({"node": "gway-001", **task}, declared="execute")
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            with self.assertRaises(PermissionError):
                self.task_status_call({"node": "gway-001", **task})
        channel.call.assert_not_called()

    def test_execute_admitted_exact_status_uses_read_transport_and_preserves_fallback(self):
        from gway_remote.mcp_https_read_contract import TASK_STATUS
        channel = self.fed.agentops_status_channel
        channel.task_reads = True
        args = {"task_id": "b" * 32}
        call = lambda: self.task_status_call({"node": "gway-001", **args}, scope="execute")
        channel.call.return_value = {"error": "task_not_found"}
        self.assertEqual(call(), {"error": "task_not_found"})
        channel.call.assert_called_once_with(TASK_STATUS, args)
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call()
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call()
        self.ssh.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_call", "provider": "agentops",
            "tool": "task_status", "arguments": args,
        }, trusted_scope="execute")

    def test_repo_context_only_checks_can_use_https_after_existing_admission(self):
        channel = self.fed.agentops_status_channel
        tool = "repo__context"
        route = ("gway-001", "repo", "context", "read", True)
        routes = {tool: (*route, {"gway-001": route})}
        args = {"node": "gway-001", "repository": "arthexis/gway-remote", "number": 977,
                "sections": ["checks"]}

        def call(arguments):
            return self.fed.call(tool, arguments, authorized_scope="read", routes=routes)

        channel.repo_reads = frozenset()
        call(args)
        channel.call.assert_not_called()
        channel.repo_reads = frozenset({sc.REPO_CONTEXT_CHECKS})
        for updates in ({"sections": []}, {"sections": ["checks", "reviews"]},
                        {"include_workflow_jobs": True}, {"number": True}):
            call({**args, **updates})
        call({k: v for k, v in args.items() if k != "sections"})
        channel.call.assert_not_called()
        self.assertIsNone(self.fed.bounded_read_provider(tool, args))
        self.ssh.invoke.reset_mock()
        call(args)
        channel.call.assert_called_once_with(sc.REPO_CONTEXT_CHECKS,
                                             {k: v for k, v in args.items() if k != "node"})
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call(args)
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call(args)
        self.ssh.invoke.assert_called_once()

    def test_task_list_admits_only_explicit_small_pages(self):
        channel = self.fed.agentops_status_channel
        route = ("gway-001", "agentops", "task_list", "read", True)
        tool = "agentops__task_list"
        routes = {tool: (*route, {"gway-001": route})}
        channel.task_list = True

        def call(**values):
            return self.fed.call(tool, {"node": "gway-001", **values},
                                 authorized_scope="read", routes=routes)

        for values in ({}, {"limit": 11}, {"limit": True}, {"limit": 10, "cursor": "bad"}):
            call(**values)
        channel.call.assert_not_called()
        self.assertEqual(self.ssh.invoke.call_count, 4)
        self.ssh.invoke.reset_mock()

        page = {"limit": 10, "cursor": "v1.0000000000000000." + "a" * 32}
        call(**page)
        channel.call.assert_called_once_with(sc.TASK_LIST, page)
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call(**page)
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call(**page)
        self.ssh.invoke.assert_called_once()

    def test_opt_in_ledger_pagers_keep_legacy_and_audit_off_https(self):
        channel = self.fed.agentops_status_channel
        for op, tool, page in (
            (sc.SCHEDULED_LIST, "scheduled_list", {"limit": 2}),
            (sc.RECURRING_LIST, "recurring_list", {"section": "issues", "limit": 2}),
        ):
            name = "agentops__" + tool
            route = ("gway-001", "agentops", tool, "read", True)
            routes = {name: (*route, {"gway-001": route})}

            def call(args):
                return self.fed.call(name, {"node": "gway-001", **args},
                                     authorized_scope="read", routes=routes)

            self.ssh.reset_mock()
            channel.reset_mock(side_effect=True)
            channel.ledger_pages = frozenset()
            call(page)
            channel.ledger_pages = {op}
            for invalid in ({}, {**page, "limit": True}, {**page, "limit": 11},
                            {**page, "cursor": "bad/"},
                            {**page, "section": "audit"}):
                call(invalid)
            channel.call.assert_not_called()
            self.assertEqual(self.ssh.invoke.call_count, 6)

            self.ssh.reset_mock()
            call(page)
            channel.call.assert_called_once_with(op, page)
            channel.call.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                call(page)
            self.ssh.invoke.assert_not_called()
            channel.call.side_effect = sc.NotDispatched
            call(page)
            self.ssh.invoke.assert_called_once()

    def test_recent_reads_discover_first_and_keep_existing_fallback(self):
        repo = {"repository": "arthexis/gway-remote"}
        channel = self.fed.agentops_status_channel
        for provider, tool, op, args, bad in (
                ("repo", "github_workflow_list", sc.WORKFLOW_LIST,
                 {**repo, "limit": 5, "page": 1},
                 [repo, {**repo, "limit": 11}, {**repo, "limit": True}, {**repo, "limit": 5, "page": 51}]),
                ("repo", "issue", sc.REPO_ISSUE, {**repo, "number": 981},
                 [repo, {**repo, "number": True}, {**repo, "number": 981, "path": "."}]),
                ("repo", "prs", sc.REPO_PRS, {**repo, "number": 981},
                 [repo, {**repo, "number": True}, {**repo, "number": 2**31},
                  {**repo, "number": 981, "event_limit": 1000}]),
                ("repo", "github_workflow_health", sc.WORKFLOW_HEALTH,
                 {**repo, "branch": "main", "limit": 5},
                 [repo, {**repo, "limit": 21}, {**repo, "limit": 5, "page": 2}]),
                ("repo", "reviews", sc.REVIEW_SUMMARY,
                 {**repo, "number": 977, "summary_only": True},
                 [{**repo, "number": 977}, {**repo, "number": 977, "summary_only": False},
                  {**repo, "number": 977, "summary_only": 1}]),
                ("repo", "pr", sc.REPO_PR, {**repo, "number": 977},
                 [repo, {**repo, "number": True}, {**repo, "number": 0}, {**repo, "number": 977, "include_files": True}]),
                ("agentops", "observe", sc.OBSERVE_SUMMARY,
                 {"ref": "arthexis/example#3", "at": "2026-10-13T15:00:00Z", "summary_only": True},
                 [{"ref": "arthexis/example#3", "at": "2026-10-13T15:00:00Z"},
                  {"ref": "arthexis/example#3", "at": "2026-13-13T15:00:00Z", "summary_only": True},
                  {"ref": "arthexis/..#3", "at": "2026-10-13T15:00:00Z", "summary_only": True}]),
                ("agentops", "daily_health_status", sc.DAILY_HEALTH_STATUS, {},
                 [{"task_id": "any"}, {"include_logs": True}])):
            with self.subTest(tool=tool):
                name = provider + "__" + tool
                route = ("gway-001", provider, tool, "read", True)
                routes = {name: (*route, {"gway-001": route})}
                call = lambda values: self.fed.call(name, {"node": "gway-001", **values},
                                                   authorized_scope="read", routes=routes)
                channel.reset_mock(side_effect=True)
                self.ssh.reset_mock()
                channel.repo_reads = frozenset()
                channel.daily_health = False
                channel.observe_summary = False
                call(args)
                channel.repo_reads = {op}
                channel.daily_health = op == sc.DAILY_HEALTH_STATUS
                channel.observe_summary = op == sc.OBSERVE_SUMMARY
                for values in bad:
                    call(values)
                channel.call.assert_not_called()
                self.assertEqual(self.ssh.invoke.call_count, 1 + len(bad))
                self.ssh.reset_mock()
                self.assertIsNone(self.fed.bounded_read_provider(name, {"node": "gway-001", **args}))
                call(args)
                channel.call.assert_called_once_with(op, args)
                channel.call.side_effect = TimeoutError
                with self.assertRaises(TimeoutError):
                    call(args)
                self.ssh.invoke.assert_not_called()
                channel.call.side_effect = sc.NotDispatched
                call(args)
                self.ssh.invoke.assert_called_once_with("gway-001", {
                    "operation": "provider_read", "provider": provider,
                    "tool": tool, "arguments": args,
                }, trusted_scope="read")
                with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
                    with self.assertRaises(PermissionError):
                        sc.read_request(op, args)

    def test_workspace_status_preserves_scope_validation_and_no_replay(self):
        from gway_remote.mcp_https_read_contract import WORKSPACE_STATUS
        channel = self.fed.agentops_status_channel
        args = {"node": "gway-001", "session_id": "a" * 32}
        route = ("gway-001", "agentops", "workspace_session_status", "read", True)
        tool = "agentops__workspace_session_status"
        routes = {tool: (*route, {"gway-001": route})}
        call = lambda values: self.fed.call(tool, values, authorized_scope="read", routes=routes)
        channel.workspace_status = False
        call(args)
        self.ssh.invoke.assert_called_once()
        self.ssh.invoke.reset_mock()
        channel.workspace_status = True
        call({**args, "session_id": "A" * 32})
        channel.call.assert_not_called()
        self.ssh.invoke.reset_mock()
        call(args)
        channel.call.assert_called_once_with(WORKSPACE_STATUS, {"session_id": "a" * 32})
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call(args)
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call(args)
        self.ssh.invoke.assert_called_once()

    def test_recurring_get_preserves_scope_validation_and_no_replay(self):
        from gway_remote.mcp_https_read_contract import RECURRING_GET
        channel = self.fed.agentops_status_channel
        args = {"node": "gway-001", "definition_id": "a" * 64}
        route = ("gway-001", "agentops", "recurring_get", "read", True)
        tool = "agentops__recurring_get"
        routes = {tool: (*route, {"gway-001": route})}
        call = lambda values: self.fed.call(tool, values, authorized_scope="read", routes=routes)
        channel.recurring_get = False
        call(args)
        self.ssh.invoke.assert_called_once()
        self.ssh.invoke.reset_mock()
        channel.recurring_get = True
        call({**args, "definition_id": "A" * 64})
        channel.call.assert_not_called()
        self.ssh.invoke.reset_mock()
        call(args)
        channel.call.assert_called_once_with(RECURRING_GET, {"definition_id": "a" * 64})
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call(args)
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call(args)
        self.ssh.invoke.assert_called_once()

    def test_cancel_opt_in_requires_execute_and_never_replays_unknown_delivery(self):
        from gway_remote.mcp_https_read_contract import TASK_CANCEL
        channel = self.fed.agentops_status_channel
        args = {"node": "gway-001", "task_id": "c" * 32}
        route = ("gway-001", "agentops", "task_cancel", "execute", True)
        tool = "agentops__task_cancel"
        routes = {tool: (*route, {"gway-001": route})}
        call = lambda scope="execute": self.fed.call(tool, args, authorized_scope=scope, routes=routes)
        channel.task_cancel = False
        call()
        self.ssh.invoke.assert_called_once()
        self.ssh.invoke.reset_mock()
        channel.task_cancel = True
        with self.assertRaises(PermissionError):
            call("read")
        channel.call.assert_not_called()
        channel.call.return_value = {"state": "synthetic-cancelled"}
        self.assertEqual(call(), {"state": "synthetic-cancelled"})
        channel.call.assert_called_once_with(TASK_CANCEL, {"task_id": "c" * 32}, trusted_scope="execute")
        channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            call()
        self.ssh.invoke.assert_not_called()
        channel.call.side_effect = sc.NotDispatched
        call()
        self.ssh.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_call", "provider": "agentops", "tool": "task_cancel",
            "arguments": {"task_id": "c" * 32},
        }, trusted_scope="execute")

    def test_worker_execute_contract_reuses_live_provider_verb_without_raw_commands(self):
        from gway_remote.mcp_https_read_contract import TASK_CANCEL, execute_request
        args = {"task_id": "c" * 32}
        with self.assertRaises(PermissionError):
            execute_request(TASK_CANCEL, args, trusted_scope="read")
        for operation, candidate in [(TASK_CANCEL, {**args, "command": "false"}), ("node_exec", args)]:
            with self.assertRaises(ValueError):
                execute_request(operation, candidate, trusted_scope="execute")
        with patch("gway_remote.node_exec_protocol.serve_one",
                   return_value={"node": "gway-001", "request_id": "1" * 32,
                                 "result": {"state": "synthetic"}}) as serve:
            self.assertEqual(sc._run_https_execute(TASK_CANCEL, args, "1" * 32), {"state": "synthetic"})
        self.assertEqual(json.loads(serve.call_args.args[0]), {"operation": "provider_call",
                         "provider": "agentops", "tool": "task_cancel", "arguments": args,
                         "node": "gway-001", "request_id": "1" * 32})

    def test_combined_credential_can_use_only_the_exact_read_transport(self):
        from gway_remote.mcp_bearer_gateway import admitted_federated_scope
        from gway_remote.mcp_https_read_contract import TASK_STATUS
        name = "agentops__task_status"
        route = ("gway-001", "agentops", "task_status", "read", True)
        routes = {name: (*route, {"gway-001": route})}
        args = {"node": "gway-001", "task_id": "a" * 32}
        scope = lambda read, execute, **kw: admitted_federated_scope(
            self.fed, kw.get("name", name), kw.get("args", args), kw.get("routes", routes),
            has_read=read, has_exec=execute)
        channel = self.fed.agentops_status_channel
        channel.task_reads = True
        self.assertEqual(scope(True, True), "read")
        self.assertEqual(scope(False, True), "execute")
        self.assertEqual(scope(True, False), "read")
        self.assertEqual(scope(True, True, name="agentops__submit"), "execute")
        self.assertEqual(scope(True, True, args={"task_id": "a" * 32}), "execute")
        self.assertEqual(scope(True, True, args={**args, "unexpected": True}), "execute")
        self.assertEqual(scope(True, True, args={**args, "node": "gway-005"}), "execute")
        for changed in ((*route[:4], False), (*route[:3], "execute", True)):
            self.assertEqual(scope(True, True, routes={name: (*changed, {"gway-001": changed})}), "execute")
        self.fed.call(name, args, authorized_scope=scope(True, True), routes=routes)
        channel.call.assert_called_once_with(TASK_STATUS, {"task_id": "a" * 32})
        self.ssh.invoke.assert_not_called()
        channel.task_reads = False
        self.assertEqual(scope(True, True), "execute")

    def test_task_status_node_validates_exact_id_and_uses_existing_read_verb(self):
        from gway_remote.mcp_https_read_contract import TASK_STATUS
        args = {"task_id": "a" * 32}
        rid = "b" * 32
        receipt = {"error": "task_not_found"}
        with patch("gway_remote.node_exec_protocol.serve_one", return_value={
            "node": "gway-001", "request_id": rid, "result": receipt,
        }) as run:
            for invalid in ({}, {"task_id": "A" * 32}, {**args, "node": "gway-005"}):
                with self.assertRaises(ValueError):
                    sc._run_https_read(TASK_STATUS, invalid, rid)
            run.assert_not_called()
            self.assertIs(sc._run_https_read(TASK_STATUS, args, rid), receipt)
            self.assertEqual(json.loads(run.call_args.args[0]), {
                "node": "gway-001", "request_id": rid, "operation": "provider_read",
                "provider": "agentops", "tool": "task_status", "arguments": args,
            })
            self.assertEqual(run.call_args.kwargs, {"trusted_relay": True})

    def test_other_reads_never_use_extended_transport(self):
        self.fed.agentops_status_channel.extended_reads = True
        self.fed.direct_bounded_read("agentops__issues", {"node": "gway-001"})
        self.fed.agentops_status_channel.call.assert_not_called()
        self.ssh.invoke.assert_called_once()

    def test_node_rejects_unlisted_or_untyped_operations_before_execution(self):
        from gway_remote.mcp_https_read_contract import ANDROID, GITHUB
        with patch("gway_remote.node_exec_protocol.serve_one") as run:
            for op, args in (("repo__github_workflow_dispatch", {}),
                             (ANDROID, {"wake_if_needed": True}),
                             (GITHUB, {"repository": "arthexis/gway-remote", "run_id": True}),
                             (GITHUB, {"repository": "../other", "run_id": 1}),
                             (GITHUB, {"repository": "arthexis/remote", "run_id": 1, "scope": "execute"})):
                with self.subTest(op=op, args=args), self.assertRaises(ValueError):
                    sc._run_https_read(op, args, "1" * 32)
            run.assert_not_called()

    def test_assignments_reuse_existing_node_read_admission(self):
        from gway_remote.mcp_https_read_contract import ASSIGNMENTS
        channel = self.fed.agentops_status_channel
        channel.extended_reads = True
        args = {"limit": 5, "cursor": "page_2"}
        self.fed.direct_bounded_read("agentops__assignment_candidates", {"node": "gway-001", **args})
        channel.call.assert_called_with(ASSIGNMENTS, args)
        self.ssh.invoke.assert_not_called()

    def test_odoo_query_stays_on_existing_ssh_route(self):
        channel = self.fed.agentops_status_channel
        channel.extended_reads = True
        self.fed.direct_bounded_read("odoo__crm_opportunity_search", {"node": "gway-001", "limit": 3})
        channel.call.assert_not_called()
        self.ssh.invoke.assert_called_once_with("gway-001", {
            "operation": "provider_read", "provider": "odoo",
            "tool": "crm_opportunity_search", "arguments": {"limit": 3},
        }, trusted_scope="read")

    def test_node_rejects_invalid_page_fields_and_caller_scope(self):
        from gway_remote.mcp_https_read_contract import ASSIGNMENTS
        with patch("gway_remote.node_exec_protocol.serve_one") as run:
            for op, args in ((sc.COMMIT_CHECKS, {"repository": "example/project", "sha": "b" * 39}),
                             (ASSIGNMENTS, {"limit": True}),
                             (ASSIGNMENTS, {"cursor": "./not_an_opaque_cursor"}),
                             ("odoo_crm_opportunity_search", {"limit": 3}),
                             (ASSIGNMENTS, {"scope": "execute"})):
                with self.subTest(op=op, args=args), self.assertRaises(ValueError):
                    sc._run_https_read(op, args, "1" * 32)
            run.assert_not_called()

    def test_worker_builds_only_the_existing_read_verb(self):
        rid = "a" * 32
        with patch("gway_remote.node_exec_protocol.serve_one",
                   return_value={"node": "gway-001", "request_id": rid, "result": {"ok": True}}) as run:
            self.assertEqual(sc._agentops_status(rid), {"ok": True})
        args, kwargs = run.call_args
        self.assertEqual(kwargs, {"trusted_relay": True})
        self.assertEqual(json.loads(args[0]), {"node": "gway-001", "request_id": rid,
            "operation": "provider_read", "provider": "agentops", "tool": "status", "arguments": {}})


class LoopbackTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.path = Path(directory.name)
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cls.path, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-nodes", "-days", "1", "-subj", "/CN=Test CA", "-keyout", "ca.key", "-out", "ca.pem")
        for name, ext in (("server", "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"),
                          ("node", "extendedKeyUsage=clientAuth\n"),
                          ("other", "extendedKeyUsage=clientAuth\n")):
            openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", f"/CN={name}", "-keyout", f"{name}.key", "-out", f"{name}.csr")
            (cls.path / "ext").write_text(ext)
            openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                    "-CAcreateserial", "-days", "1", "-extfile", "ext", "-out", f"{name}.pem")
        cls.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert((cls.path / "node.pem").read_text())).hexdigest()

    def setUp(self):
        self.channel = sc.StatusChannel(workers=1, poll_seconds=0.5, call_seconds=1)
        original_poll = self.channel.poll
        self.waiting = threading.Event()
        def notify(slot):
            # Signal under the exact condition lock; call() cannot see a
            # false-ready worker between the signal and insertion in poll().
            with self.channel._lock:
                self.waiting.set()
                return original_poll(slot)
        self.channel.poll = notify
        tls = sc.make_listener(("127.0.0.1", 0), self.channel,
            cert=self.path / "server.pem", key=self.path / "server.key",
            client_ca=self.path / "ca.pem", client_pin=self.pin)
        thread = threading.Thread(target=tls.serve_forever, kwargs={"poll_interval": 0.03})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(tls.server_close)
        self.addCleanup(tls.shutdown)
        self.port = tls.server_address[1]

    def connect(self, name="node", host="localhost"):
        context = ssl.create_default_context(cafile=self.path / "ca.pem")
        if name is not None:
            context.load_cert_chain(self.path / (name + ".pem"), self.path / (name + ".key"))
        connection = HTTPSConnection(host, self.port, context=context, timeout=2)
        self.addCleanup(connection.close)
        return connection

    def exchange(self, connection, body, path=sc.PATH):
        connection.request("POST", path, json.dumps(body).encode())
        with connection.getresponse() as reply:
            return reply.status, reply.read()

    def test_v2_worker_negotiates_only_when_enabled(self):
        until = self.connect()
        with self.assertRaises(sc.UnsupportedWire):
            sc.worker_session(until, extended_reads=True)
        # The v1 socket remains compatible with a v2 gateway.
        self.channel.extended_reads = True
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.exchange, c, {"poll": True})
            self.assertTrue(self.waiting.wait(2))
            from gway_remote.mcp_https_read_contract import ANDROID
            with self.assertRaises(sc.NotDispatched):
                self.channel.call(ANDROID, {})
            c_status = pool.submit(self.channel.call)
            status, raw = pending.result(2)
            self.assertEqual(status, 200)
            self.assertEqual(set(json.loads(raw)), {"request"})
            self.assertEqual(self.exchange(c, {"request": json.loads(raw)["request"],
                                                "result": {"ok": True}}), (204, b""))
            self.assertEqual(c_status.result(2), {"ok": True})

    def test_v2_tls_delivers_exact_provider_payloads(self):
        from gway_remote.mcp_https_read_contract import ANDROID, GITHUB
        self.channel.extended_reads = True
        for op, args in ((ANDROID, {}), (GITHUB, {"repository": "arthexis/gway-remote", "run_id": 13})):
            c = self.connect()
            entered = threading.Event()
            self.waiting.clear()
            def read(operation, arguments, request):
                self.assertEqual((operation, arguments), (op, args))
                self.assertEqual(len(request), 32)
                entered.set()
                return {"sample": "z" * (70_000 if op == GITHUB else 5)}
            with ThreadPoolExecutor() as pool:
                worker = pool.submit(sc.worker_session, c, extended_reads=True, read_extended=read,
                                     clock=lambda: 60 if entered.is_set() else 0)
                self.assertTrue(self.waiting.wait(2))
                self.assertEqual(len(self.channel.call(op, args)["sample"]), 70_000 if op == GITHUB else 5)
                worker.result(2)
                c.close()
            with self.channel._lock:
                self.assertTrue(self.channel._lock.wait_for(lambda: not self.channel._active, timeout=2))

    def test_v3_defaults_off_and_v2_cannot_receive_page_reads(self):
        from gway_remote.mcp_https_read_contract import ASSIGNMENTS
        self.channel.extended_reads = True
        with self.assertRaises(sc.UnsupportedWire):
            sc.worker_session(self.connect(), extended_reads=True, page_reads=True)
        self.channel.page_reads = True
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.exchange, c, {"poll": True}, sc.PATH_V2)
            self.assertTrue(self.waiting.wait(2))
            with self.assertRaises(sc.NotDispatched):
                self.channel.call(ASSIGNMENTS, {"limit": 5})
            pending = pool.submit(self.channel.call)
            _, raw = future.result(2)
            rid = json.loads(raw)["request"]
            self.exchange(c, {"request": rid, "result": {"ok": 1}}, sc.PATH_V2)
            self.assertEqual(pending.result(2), {"ok": 1})

    def test_v3_worker_offer_limits_delivery_on_its_socket(self):
        from gway_remote.mcp_https_read_contract import AGENTOPS, GITHUB, ASSIGNMENTS
        self.channel.extended_reads = self.channel.page_reads = True
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.exchange, c, {"poll": True,
                "offers": [AGENTOPS, GITHUB, "github_commit_checks", "future_unapproved_read"]}, sc.PATH_V3)
            self.assertTrue(self.waiting.wait(2))
            with self.assertRaises(sc.NotDispatched):
                self.channel.call(ASSIGNMENTS, {})
            args = {"repository": "example/api", "run_id": 42}
            pending = pool.submit(self.channel.call, GITHUB, args)
            _, raw = future.result(2)
            job = json.loads(raw)
            self.assertEqual((job["operation"], job["arguments"]), (GITHUB, args))
            self.exchange(c, {"request": job["request"], "result": {"passed": True}}, sc.PATH_V3)
            self.assertEqual(pending.result(2), {"passed": True})
            s, _ = self.exchange(c, {"poll": True, "offers": [AGENTOPS, ASSIGNMENTS]}, sc.PATH_V3)
            self.assertEqual(s, 400)

    def test_v3_real_tls_roundtrip_with_opaque_page_cursor(self):
        from gway_remote.mcp_https_read_contract import ASSIGNMENTS
        self.channel.extended_reads = self.channel.page_reads = True
        connection = self.connect()
        handled = threading.Event()
        args = {"limit": 10, "cursor": "next_9"}
        def read(operation, arguments, request):
            self.assertEqual((operation, arguments), (ASSIGNMENTS, args))
            handled.set()
            return {"rows": 10}
        with ThreadPoolExecutor() as pool:
            worker = pool.submit(sc.worker_session, connection, extended_reads=True, page_reads=True,
                                 read_extended=read, clock=lambda: 60 if handled.is_set() else 0)
            self.assertTrue(self.waiting.wait(2))
            self.assertEqual(self.channel.call(ASSIGNMENTS, args), {"rows": 10})
            worker.result(2)

    def test_cancel_real_tls_requires_both_flags_and_explicit_execute(self):
        from gway_remote.mcp_https_read_contract import TASK_CANCEL
        self.channel.extended_reads = self.channel.page_reads = self.channel.task_reads = True
        args = {"task_id": "c" * 32}
        for server_enabled, worker_enabled in ((False, True), (True, False), (True, True)):
            self.channel.task_cancel = server_enabled
            self.waiting.clear()
            connection = self.connect()
            handled = threading.Event()
            executed = []

            def execute(operation, arguments, _):
                executed.append((operation, arguments))
                handled.set()
                return {"state": "synthetic-cancelled"}

            with ThreadPoolExecutor() as pool:
                worker = pool.submit(sc.worker_session, connection, extended_reads=True,
                                     page_reads=True, task_reads=True, task_cancel=worker_enabled,
                                     execute_extended=execute,
                                     read_extended=lambda *_: handled.set() or {"control": True},
                                     clock=lambda: 60 if handled.is_set() else 0)
                self.assertTrue(self.waiting.wait(2))
                with self.assertRaises(PermissionError):
                    self.channel.call(TASK_CANCEL, args)
                if server_enabled and worker_enabled:
                    self.assertEqual(self.channel.call(TASK_CANCEL, args, trusted_scope="execute"),
                                     {"state": "synthetic-cancelled"})
                    self.assertEqual(executed, [(TASK_CANCEL, args)])
                else:
                    with self.assertRaises(sc.NotDispatched):
                        self.channel.call(TASK_CANCEL, args, trusted_scope="execute")
                    self.channel.call()
                    self.assertEqual(executed, [])
                worker.result(3)
                connection.close()
            with self.channel._lock:
                self.assertTrue(self.channel._lock.wait_for(lambda: not self.channel._active, timeout=2))

    def test_v3_exact_lookups_require_both_endpoints_and_preserve_result(self):
        from gway_remote.mcp_https_read_contract import TASK_STATUS, SCHEDULED_GET
        self.channel.extended_reads = self.channel.page_reads = True
        for operation, flag, args in (
                (TASK_STATUS, "task_reads", {"task_id": "f" * 32}),
                (SCHEDULED_GET, "scheduled_get", {"schedule_id": "f" * 64}),
                (sc.WORKSPACE_STATUS, "workspace_status", {"session_id": "f" * 32}),
                (sc.TASK_LIST, "task_list", {"limit": 10}),
                (sc.DAILY_HEALTH_STATUS, "daily_health", {})):
            self._assert_exact_tls_lookup(operation, flag, args)

    def test_recurring_real_tls_preserves_utf8_and_the_stdio_result_bound(self):
        from gway_remote.mcp_https_read_contract import RECURRING_GET
        self.channel.extended_reads = self.channel.page_reads = True
        synthetic = {"content": [{"type": "text", "text": "界" * 21000}]}
        self.assertLess(len(json.dumps(synthetic, ensure_ascii=False).encode()), 65536)
        self._assert_exact_tls_lookup(RECURRING_GET, "recurring_get",
                                      {"definition_id": "b" * 64}, synthetic)

    def test_ledger_pages_negotiate_each_operation_and_preserve_utf8(self):
        self.channel.extended_reads = self.channel.page_reads = True
        data = {"content": [{"type": "text", "text": "界" * 20000}]}
        for operation, args in ((sc.SCHEDULED_LIST, {"limit": 2}),
                                (sc.RECURRING_LIST, {"section": "issues", "limit": 2})):
            self._assert_exact_tls_lookup(operation, "ledger_pages", args, data)

    def test_repo_real_tls_preserves_near_limit_result_only_for_negotiated_op(self):
        self.channel.extended_reads = self.channel.page_reads = True
        # Near the carrier limit; the typed envelope may exceed 256 KiB,
        # but the result itself can never do so.
        data = {"content": [{"type": "text", "text": "x" * (sc.MAX_BODY_V2 - 50)}]}
        rsize = len(json.dumps(data, separators=(",", ":")).encode())
        self.assertLessEqual(rsize, sc.MAX_BODY_V2)
        self.assertGreater(rsize + 57, sc.MAX_BODY_V2)
        for operation, params in ((sc.COMMIT_CHECKS, {"sha": "c" * 40}),
                                  (sc.WORKFLOW_RUNS, {"page": 2, "limit": 5}),
                                  (sc.BRANCH_RULES, {"branch": "main"}),
                                  (sc.REPO_CONTEXT_CHECKS, {"number": 977, "sections": ["checks"]}),
                                  (sc.WORKFLOW_LIST, {"limit": 5, "page": 1}),
                                  (sc.REPO_PR, {"number": 977}),
                                  (sc.REPO_ISSUE, {"number": 981}),
                                  (sc.REPO_PRS, {"number": 981}),
                                  (sc.WORKFLOW_HEALTH, {"limit": 5, "branch": "main"}),
                                  (sc.REVIEW_SUMMARY, {"number": 977, "summary_only": True})):
            self._assert_exact_tls_lookup(operation, "repo_reads",
                                          {"repository": "arthexis/gway-remote", **params}, data)

    def test_repo_prs_changed_revision_reconnects_without_losing_other_offers(self):
        self.channel.extended_reads = self.channel.page_reads = True
        self.channel.repo_reads = frozenset({sc.REPO_PRS, sc.REPO_ISSUE})
        args = {"repository": "arthexis/gway-remote", "number": 981}
        approved = threading.Event()
        approved.set()
        handled = threading.Event()

        def read(op, arguments, _request):
            self.assertEqual(arguments, args)
            if op == sc.REPO_PRS:
                approved.clear()
            else:
                self.assertEqual(op, sc.REPO_ISSUE)
                handled.set()
            return {"synthetic": True}

        with (patch.object(sc, "_repo_prs_available", side_effect=approved.is_set),
              ThreadPoolExecutor() as pool):
            first = self.connect()
            worker = pool.submit(sc.worker_session, first, extended_reads=True,
                                 page_reads=True, repo_reads=self.channel.repo_reads,
                                 read_extended=read)
            self.assertTrue(self.waiting.wait(2))
            self.assertEqual(self.channel.call(sc.REPO_PRS, args), {"synthetic": True})
            # Capability changes cannot be published on an active connection.
            worker.result(2)
            first.close()
            with self.channel._lock:
                self.assertTrue(self.channel._lock.wait_for(
                    lambda: not self.channel._active, timeout=2))
            self.waiting.clear()
            second = self.connect()
            worker = pool.submit(sc.worker_session, second, extended_reads=True,
                                 page_reads=True, repo_reads=self.channel.repo_reads,
                                 read_extended=read, clock=lambda: 60 if handled.is_set() else 0)
            self.assertTrue(self.waiting.wait(2))
            with self.assertRaises(sc.NotDispatched):
                self.channel.call(sc.REPO_PRS, args)
            self.assertEqual(self.channel.call(sc.REPO_ISSUE, args), {"synthetic": True})
            worker.result(2)
            second.close()

    def test_repo_prs_tls_receipt_preserves_result_and_rejects_invalid_evidence(self):
        self.channel.extended_reads = self.channel.page_reads = True
        self.channel.repo_reads = frozenset({sc.REPO_PRS})
        args = {"repository": "arthexis/gway-remote", "number": 981}
        base = {"repository": args["repository"], "issue": args["number"],
                "kind": "issue_pull_requests", "pull_requests_truncated": False,
                "summary": {"pull_requests": 1, "events_scanned": 1, "timeline_truncated": False},
                "pull_requests": [{"repository": "arthexis/gway-box", "number": 17}]}
        for changes, envelope, outcome in (({}, {}, "returned"),
                                            ({"pull_requests": [{}]}, {}, "invalid_result"),
                                            ({"issue": 982}, {}, "invalid_result"),
                                            ({}, {"isError": True}, "invalid_result")):
            with self.subTest(outcome=outcome, changes=changes, envelope=envelope):
                connection = self.connect()
                self.waiting.clear()
                with ThreadPoolExecutor() as pool, patch("sys.stderr") as stderr:
                    waiting = pool.submit(self.exchange, connection,
                        {"poll": True, "offers": [*sorted(sc.BASE_READS), sc.REPO_PRS]}, sc.PATH_V3)
                    self.assertTrue(self.waiting.wait(2))
                    pending = pool.submit(self.channel.call, sc.REPO_PRS, args)
                    status, raw = waiting.result(2)
                    self.assertEqual(status, 200)
                    rid = json.loads(raw)["request"]
                    result = {"content": [{"type": "text", "text": json.dumps({**base, **changes})}],
                              **envelope}
                    self.assertEqual(self.exchange(connection, {"request": rid, "result": result},
                                                   sc.PATH_V3), (204, b""))
                    self.assertEqual(pending.result(2), result)
                    evidence = "".join(str(call.args[0]) for call in stderr.write.call_args_list)
                    self.assertIn("operation=github_issue_prs outcome=" + outcome, evidence)
                    self.assertNotIn(args["repository"], evidence)
                    self.assertNotIn("arthexis/gway-box", evidence)
                    self.assertNotIn(rid, evidence)
                connection.close()
                with self.channel._lock:
                    self.assertTrue(self.channel._lock.wait_for(
                        lambda: not self.channel._active, timeout=2))

    def test_observe_summary_requires_both_https_opt_ins(self):
        self.channel.extended_reads = self.channel.page_reads = True
        self._assert_exact_tls_lookup(sc.OBSERVE_SUMMARY, "observe_summary", {
            "ref": "arthexis/example#3", "at": "2026-10-13T15:00:00.000000Z", "summary_only": True,
        }, {"schema": "agentops/observe-summary/v1", "state": "finished", "delivery_confirmed": True})

    def test_observe_summary_receipt_requires_matching_compact_result(self):
        self.channel.extended_reads = self.channel.page_reads = self.channel.observe_summary = True
        args = {"ref": "arthexis/example#3", "at": "2026-10-13T15:00:00Z", "summary_only": True}
        base = {"schema": "agentops/observe-summary/v1", "issue": args["ref"],
                "at": "2026-10-13T15:00:00.000000Z", "state": "finished",
                "delivery_confirmed": False}
        cases = (
            ({}, {}, "returned"),
            ({"state": "unknown"}, {}, "returned"),
            ({"issue": "arthexis/example#4"}, {}, "invalid_summary"),
            ({"at": "2026-10-13T16:00:00.000000Z"}, {}, "invalid_summary"),
            ({"mcp_trace_id": "0" * 32}, {}, "invalid_summary"),
            ({"delivery_confirmed": 1}, {}, "invalid_summary"),
            ({"findings": {}}, {}, "invalid_summary"),
            ({}, {"isError": True}, "invalid_summary"),
        )
        for changes, envelope, expected in cases:
            with self.subTest(expected=expected, changes=changes, envelope=envelope):
                connection = self.connect()
                self.waiting.clear()
                with ThreadPoolExecutor() as pool, patch("sys.stderr") as stderr:
                    waiting = pool.submit(self.exchange, connection,
                                          {"poll": True, "offers": [*sorted(sc.BASE_READS), sc.OBSERVE_SUMMARY]}, sc.PATH_V3)
                    self.assertTrue(self.waiting.wait(2))
                    pending = pool.submit(self.channel.call, sc.OBSERVE_SUMMARY, args)
                    status, raw = waiting.result(2)
                    self.assertEqual(status, 200)
                    rid = json.loads(raw)["request"]
                    data = {**base, "mcp_trace_id": rid, **changes}
                    result = {"content": [{"type": "text", "text": json.dumps(data)}], **envelope}
                    self.assertEqual(self.exchange(connection, {"request": rid, "result": result},
                                                   sc.PATH_V3), (204, b""))
                    self.assertEqual(pending.result(2), result)
                    evidence = "".join(str(call.args[0]) for call in stderr.write.call_args_list)
                    self.assertIn("operation=agentops_observe_summary outcome=" + expected, evidence)
                    self.assertNotIn(rid, evidence)
                    self.assertNotIn(args["ref"], evidence)
                connection.close()
                with self.channel._lock:
                    self.assertTrue(self.channel._lock.wait_for(
                        lambda: not self.channel._active, timeout=2))

    def _assert_exact_tls_lookup(self, operation, flag, args, synthetic=None):
        if synthetic is None:
            synthetic = {"receipt": {"state": "complete", "target": "synthetic"}}
        for listener_opt_in, worker_opt_in in ((False, True), (True, False), (True, True)):
            options = {flag: worker_opt_in}
            if flag in ("repo_reads", "ledger_pages"):
                setattr(self.channel, flag, frozenset({operation}) if listener_opt_in else frozenset())
                options[flag] = frozenset({operation}) if worker_opt_in else frozenset()
            else:
                setattr(self.channel, flag, listener_opt_in)
            self.waiting.clear()
            connection = self.connect()
            handled = threading.Event()

            def read(actual, arguments, _request):
                self.assertEqual((actual, arguments), (operation, args))
                handled.set()
                return synthetic

            with (patch.object(sc, "_repo_prs_available", return_value=True),
                  ThreadPoolExecutor() as pool):
                worker = pool.submit(sc.worker_session, connection, extended_reads=True,
                                     page_reads=True, **options,
                                     read_extended=lambda op, a, r: read(op, a, r) if op == operation
                                     else (handled.set() or {"control": True}),
                                     clock=lambda: 60 if handled.is_set() else 0)
                self.assertTrue(self.waiting.wait(2))
                if listener_opt_in and worker_opt_in:
                    self.assertEqual(self.channel.call(operation, args), synthetic)
                else:
                    with self.assertRaises(sc.NotDispatched):
                        self.channel.call(operation, args)
                    self.channel.call()
                worker.result(3)
                connection.close()
            with self.channel._lock:
                self.assertTrue(self.channel._lock.wait_for(lambda: not self.channel._active, timeout=2))
        setattr(self.channel, flag, frozenset() if flag in ("repo_reads", "ledger_pages") else False)

    def test_same_tls_connection_can_deliver_two_status_reads(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            for n in (1, 2):
                self.waiting.clear()
                reply = pool.submit(self.exchange, c, {"poll": True})
                self.assertTrue(self.waiting.wait(2))
                pending = pool.submit(self.channel.call)
                status, raw = reply.result(2)
                self.assertEqual(status, 200)
                if n == 1:
                    peer = c.sock
                self.assertIs(c.sock, peer)
                rid = json.loads(raw)["request"]
                self.assertEqual(self.exchange(c, {"request": rid, "result": {"n": n}}), (204, b""))
                self.assertEqual(pending.result(2), {"n": n})

    def test_worker_session_executes_real_protocol_and_reconnects_without_replay(self):
        c = self.connect()
        entered = threading.Event()
        def read(_):
            entered.set()
            return {"ok": True}
        with ThreadPoolExecutor() as pool:
            worker = pool.submit(sc.worker_session, c, read, clock=lambda: 50 if entered.is_set() else 0)
            self.assertTrue(self.waiting.wait(2))
            self.assertEqual(self.channel.call(), {"ok": True})
            worker.result(2)

    def test_both_tls_trust_checks_are_required(self):
        for name, host in ((None, "localhost"), ("other", "localhost"), ("node", "127.0.0.1")):
            with self.subTest(name=name, host=host), self.assertRaises((HTTPException, OSError)):
                self.exchange(self.connect(name, host), {"poll": True})
        with self.assertRaises(sc.NotDispatched):
            self.channel.call()

    def test_no_generic_operations_or_unsolicited_result(self):
        for body in ({"tool": "submit"}, {"node": "gway-004", "poll": True},
                     {"poll": 1}, {"request": "a" * 32, "result": {"ok": True}}):
            self.assertEqual(self.exchange(self.connect(), body), (400, b""))
        with self.assertRaises(sc.NotDispatched):
            self.channel.call()

    def test_busy_worker_cannot_receive_another_job_or_accept_result_on_other_socket(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            reply = pool.submit(self.exchange, c, {"poll": True})
            self.assertTrue(self.waiting.wait(2))
            pending = pool.submit(self.channel.call)
            status, raw = reply.result(2)
            self.assertEqual(status, 200)
            rid = json.loads(raw)["request"]
            with self.assertRaises(sc.NotDispatched):
                self.channel.call()
            forged = {"request": rid, "result": {"ok": False}}
            self.assertEqual(self.exchange(self.connect(), forged), (400, b""))
            self.assertEqual(self.exchange(c, {"request": rid, "result": {"ok": True}}), (204, b""))
            self.assertEqual(pending.result(2), {"ok": True})

    def test_timeout_after_delivery_never_accepts_late_result(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            reply = pool.submit(self.exchange, c, {"poll": True})
            self.assertTrue(self.waiting.wait(2))
            pending = pool.submit(self.channel.call)
            _, raw = reply.result(2)
            with self.assertRaises(TimeoutError):
                pending.result(2)
            self.assertEqual(self.exchange(c, {"request": json.loads(raw)["request"],
                                               "result": {"ok": True}}), (400, b""))


if __name__ == "__main__":
    unittest.main()
