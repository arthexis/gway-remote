import unittest
from unittest.mock import patch

from gway_remote.node_exec_protocol import serve_one
from gway_remote.mcp_gateway_federation import FederatedProviders


class ProviderWireTests(unittest.TestCase):
    def test_abb_owner_outage_is_correlated_without_replaying(self):
        import json
        import subprocess
        from types import SimpleNamespace
        from gway_remote.mcp_node_providers import NodeProviderError
        from gway_remote.mcp_provider_transport import ProviderTransport, ProviderUnavailable, ProviderSSHExit

        node = "ocpp-abb-1"
        request = {"provider": "arthexis", "tool": "arthexis_drive_issue_lookup",
                   "arguments": {"locator": "private-locator"}}
        sent = []
        transport = ProviderTransport(object(), abb_read_enabled=True)
        def send(payload):
            sent.append(payload)
            return serve_one(json.dumps(payload).encode(), hostname=node, trusted_relay=True)
        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_owner_bound_wire.reserve") as reserve,
              patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[]),
              patch("gway_remote.mcp_node_providers.provider_call") as dispatch,
              patch("gway_remote.mcp_provider_transport.pinned_transport",
                    return_value=SimpleNamespace(invoke=send)),
              patch("syslog.syslog") as journal):
            for code in ("provider_unavailable", "provider_timeout"):
                dispatch.side_effect = NodeProviderError(code, provider="arthexis", stage="call")
                with self.assertRaises(ProviderUnavailable) as caught:
                    transport.invoke_principal(node, request, trusted_scope="execute",
                                               verified_principal="a"*24)
                self.assertEqual((caught.exception.node, caught.exception.code,
                                  caught.exception.request_id), (node, code, sent[-1]["request_id"]))
                self.assertEqual(reserve.call_count, len(sent))
                self.assertEqual(dispatch.call_count, len(sent))
                rows = [json.loads(c.args[1].split(" ", 1)[1]) for c in journal.call_args_list[-2:]]
                self.assertEqual([r["phase"] for r in rows], ["received", "failed"])
                self.assertEqual(rows[-1]["request_id"], sent[-1]["request_id"])
                self.assertEqual(rows[-1]["category"], code)
                self.assertEqual(rows[-1]["provider_phase"], "call")
                self.assertNotIn("private-locator", repr(rows))
            dispatch.side_effect = NodeProviderError("permission_denied", provider="arthexis")
            with self.assertRaises(NodeProviderError):
                transport.invoke_principal(node, request, trusted_scope="execute",
                                           verified_principal="a"*24)
            self.assertEqual(len(sent), 3)

        def invalid_reply(payload):
            return {"node": node, "request_id": "0"*32, "error": "provider_unavailable"}
        with patch("gway_remote.mcp_provider_transport.pinned_transport",
                   return_value=SimpleNamespace(invoke=invalid_reply)):
            with self.assertRaisesRegex(ValueError, "uncorrelated_owner_response"):
                transport.invoke_principal(node, request, trusted_scope="execute",
                                           verified_principal="a"*24)
        def bare_exit(payload):
            sent.append(payload)
            raise subprocess.CalledProcessError(255, ["private-command"], stderr=b"private-stderr")
        with patch("gway_remote.mcp_provider_transport.pinned_transport",
                   return_value=SimpleNamespace(invoke=bare_exit)):
            with self.assertRaises(ProviderSSHExit) as caught:
                transport.invoke_principal(node, request, trusted_scope="execute",
                                           verified_principal="a"*24)
            self.assertEqual(caught.exception.request_id, sent[-1]["request_id"])
            self.assertEqual(caught.exception.returncode, 255)
            self.assertNotIn("private-stderr", str(caught.exception))

    def test_configured_provider_timeout_is_correlated_without_raw_data(self):
        import json
        from types import SimpleNamespace

        from gway_remote.mcp_node_providers import NodeProviderError
        from gway_remote.mcp_provider_transport import ProviderTransport

        requests = []

        def send(payload):
            requests.append(payload)
            return serve_one(json.dumps(payload).encode(), hostname="gway-001", trusted_relay=True)

        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[]),
              patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                    side_effect=NodeProviderError("provider_timeout", stage="catalog")),
              patch("gway_remote.mcp_provider_transport.pinned_transport",
                    return_value=SimpleNamespace(invoke=send)),
              patch("syslog.syslog") as journal,
              self.assertRaisesRegex(TimeoutError, "^provider_stdio_timeout$")):
            ProviderTransport(object()).invoke(
                "gway-001", {"operation": "provider_read", "provider": "repo",
                             "tool": "github_workflow_runs", "arguments": {"name": "private-symbol"}},
                trusted_scope="read")

        self.assertEqual(len(requests), 1)
        request_id = requests[0]["request_id"]
        messages = [call.args[1] for call in journal.call_args_list]
        rows = [json.loads(row.split(" ", 1)[1]) for row in messages]
        self.assertGreaterEqual(rows[-1].pop("elapsed_ms"), 0)
        self.assertEqual(rows, [
            {"request_id": request_id, "operation": "repo_github_workflow_runs", "phase": "received"},
            {"request_id": request_id, "operation": "repo_github_workflow_runs", "phase": "failed",
             "category": "provider_timeout", "provider_phase": "catalog"},
        ])
        self.assertNotIn("private-symbol", " ".join(messages))

    def test_repo_symbols_ssh_failure_correlates_with_relay_without_raw_data(self):
        import json
        import subprocess
        from types import SimpleNamespace

        from gway_remote.mcp_node_providers import NodeProviderError
        from gway_remote.mcp_provider_transport import ProviderSSHExit, ProviderTransport

        def send(payload):
            with self.assertRaises(NodeProviderError):
                serve_one(json.dumps(payload).encode(), hostname="gway-001", trusted_relay=True)
            raise subprocess.CalledProcessError(1, ["private-command"], stderr=b"private-stderr")

        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[]),
              patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                    side_effect=NodeProviderError("provider_unavailable")),
              patch("gway_remote.mcp_provider_transport.pinned_transport",
                    return_value=SimpleNamespace(invoke=send)),
              patch("syslog.syslog") as journal,
              self.assertRaises(ProviderSSHExit) as failure):
            ProviderTransport(object()).invoke(
                "gway-001", {"operation": "provider_read", "provider": "repo",
                             "tool": "symbols", "arguments": {"name": "private-symbol"}},
                trusted_scope="read")

        error = failure.exception
        self.assertEqual((error.node, error.returncode), ("gway-001", 1))
        messages = [call.args[1] for call in journal.call_args_list]
        rows = [json.loads(row.split(" ", 1)[1]) for row in messages]
        self.assertGreaterEqual(rows[-1].pop("elapsed_ms"), 0)
        self.assertEqual(rows, [
            {"request_id": error.request_id, "operation": "repo_symbols", "phase": "received"},
            {"request_id": error.request_id, "operation": "repo_symbols", "phase": "failed",
             "category": "provider_unavailable"},
        ])
        for private in ("private-command", "private-stderr", "private-symbol"):
            self.assertNotIn(private, str(error) + " ".join(messages))

    def test_ssh_exit_delivery_evidence_uses_only_complete_pinned_reply(self):
        import io
        import json
        import subprocess
        from contextlib import redirect_stderr
        from types import SimpleNamespace
        from unittest.mock import Mock

        from gway_remote.mcp_provider_transport import ProviderSSHExit, ProviderTransport
        from gway_remote.watchtower_exec_transport import SSHTransport

        node = SimpleNamespace(node="gway-001", known_hosts="/tmp/private-hosts",
                               ssh_host_alias="gway-001", identity_file="/tmp/private-key",
                               remote_user="gway-relay", wireguard_address="10.90.0.2")
        request = {"operation": "provider_read", "provider": "repo", "tool": "symbols",
                   "arguments": {"name": "private-symbol"}}

        def wire(payload, **changes):
            return (json.dumps({"node": node.node, "request_id": payload["request_id"],
                                "result": {"private": "private-result"}, **changes}) + "\n").encode()

        # Each case executes exactly one subprocess, even for a complete reply.
        for make_reply, stderr, exit_status, state, hint, recognized in (
            (wire, b"client_loop: send disconnect: Broken pipe\n", 255,
             "correlated_result", "connection_lost", True),
            (wire, b"private-stderr", 255, "correlated_result", "unclassified", True),
            (lambda p: (json.dumps({"node": node.node, "request_id": p["request_id"],
                                    "error": "provider_timeout"}) + "\n").encode(),
             b"", 255, "correlated_error", "absent", True),
            (wire, b"", 1, "correlated_result", "absent", False),
            (wire, b"Host key verification failed.\n", 255,
             "correlated_result", "host_key", False),
            (lambda p: b"", b"gway-relay@10.90.0.2: Permission denied (publickey).\n",
             255, "absent", "authentication", False),
            (lambda p: b"", b"Host key verification failed.\n",
             255, "absent", "host_key", False),
            (lambda p: b"", b"ssh: connect to host 10.90.0.2 port 22: Connection refused\n",
             255, "absent", "connection_setup", False),
            (lambda p: b"", b"client_loop: send disconnect: Broken pipe\n",
             255, "absent", "connection_lost", False),
            (lambda p: wire(p, request_id="0"*32), b"", 255, "invalid", "absent", False),
            (lambda p: wire(p, node="gway-002"), b"", 255, "invalid", "absent", False),
            (lambda p: wire(p)[:-1], b"", 255, "invalid", "absent", False),
            (lambda p: wire(p)[:-3], b"", 255, "invalid", "absent", False),
            (lambda p: b"x"*131073, b"", 255, "invalid", "absent", False),
            (lambda p: wire(p).replace(b'"private":', b'"private": 0, "private":'),
             b"", 255, "invalid", "absent", False),
            (lambda p: wire(p, extra=True), b"", 255, "invalid", "absent", False),
        ):
            with self.subTest(state=state, hint=hint, exit_status=exit_status, recognized=recognized):
                sent = []
                def fail(argv, *, input, **kwargs):
                    payload = json.loads(input)
                    sent.append(payload)
                    raise subprocess.CalledProcessError(exit_status, ["private-command"],
                                                        output=make_reply(payload), stderr=stderr)

                run = Mock(side_effect=fail)
                transport = ProviderTransport(SSHTransport(node, run=run))
                logs = io.StringIO()
                with redirect_stderr(logs), self.assertRaises(ProviderSSHExit) as caught:
                    transport.invoke(node.node, request, trusted_scope="read")
                failure = caught.exception
                self.assertEqual((failure.reply_state, failure.ssh_hint, failure.reply_exit),
                                 (state, hint, recognized))
                self.assertEqual(failure.request_id, sent[0]["request_id"])
                self.assertEqual(run.call_count, 1)
                rows = [json.loads(line.split(" ", 1)[1]) for line in logs.getvalue().splitlines()
                        if line.startswith("gway_provider_ssh ")]
                self.assertEqual([row["phase"] for row in rows], ["ssh_start", "ssh_exit"])
                self.assertEqual({row["request_id"] for row in rows}, {failure.request_id})
                self.assertEqual(len({row["gateway_pid"] for row in rows}), 1)
                self.assertEqual(rows[-1]["reply_state"], state)
                self.assertEqual(rows[-1]["ssh_hint"], hint)
                for private in ("private-command", "private-symbol", "private-result",
                                "private-stderr", "private-hosts", "private-key", "10.90.0.2"):
                    self.assertNotIn(private, logs.getvalue() + str(failure))

    def test_execute_shaped_reviewed_call_with_reply_exit_is_not_replayed(self):
        import json
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gway_remote.mcp_provider_transport import ProviderSSHExit, ProviderTransport
        from gway_remote.watchtower_exec_transport import SSHTransport

        node = SimpleNamespace(node="gway-001", known_hosts="/tmp/private-hosts",
                               ssh_host_alias="gway-001", identity_file="/tmp/private-key",
                               remote_user="gway-relay", wireguard_address="10.90.0.2")
        def fail(argv, *, input, **kwargs):
            payload = json.loads(input)
            self.assertEqual(payload["operation"], "provider_call")
            output = (json.dumps({"node": node.node, "request_id": payload["request_id"],
                                  "result": {"ok": True}}) + "\n").encode()
            raise subprocess.CalledProcessError(255, ["private-command"], output=output)
        run = Mock(side_effect=fail)
        with self.assertRaises(ProviderSSHExit) as caught:
            ProviderTransport(SSHTransport(node, run=run)).invoke(
                node.node, {"operation": "provider_call", "provider": "repo", "tool": "symbols",
                            "arguments": {}}, trusted_scope="execute")
        self.assertTrue(caught.exception.reply_exit)
        self.assertEqual(run.call_count, 1)

    def test_force_command_requires_relay_transition_and_selected_nonroot_uid(self):
        import io
        from types import SimpleNamespace
        from gway_remote.node_exec_protocol import main

        for user, uid, real, effective in (("", "", 1000, 1000), ("other", "123", 1000, 1000),
                                           ("gway-relay", "124", 1000, 1000),
                                           ("gway-relay", "123", 0, 0),
                                           ("gway-relay", "123", 1001, 1000),
                                           ("gway-relay", "123", 1001, 1001)):
            with (self.subTest(user=user, uid=uid, real=real, effective=effective),
                  patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(b"{}"))),
                  patch("sys.stdout", io.StringIO()) as output,
                  patch.dict("os.environ", {"SUDO_USER": user, "SUDO_UID": uid}),
                  patch("os.getuid", return_value=real),
                  patch("os.geteuid", return_value=effective),
                  patch("gway_remote.node_exec_identity.selected_user", return_value="installer"),
                  patch("pwd.getpwnam", side_effect=lambda name: SimpleNamespace(
                      pw_name=name, pw_uid=123 if name == "gway-relay" else 1000)),
                  patch("gway_remote.node_exec_protocol.json.loads") as parse):
                self.assertEqual(main(), 1)
                parse.assert_not_called()
                self.assertIn("node operation rejected", output.getvalue())

    def test_relay_stdout_flush_receipt_distinguishes_local_write_failure(self):
        import io
        import json
        from types import SimpleNamespace

        from gway_remote.node_exec_protocol import main

        request = {"operation": "provider_read", "node": "gway-001", "request_id": "a"*32,
                   "provider": "repo", "tool": "symbols", "arguments": {"name": "private-symbol"}}

        class BrokenStdout(io.StringIO):
            def flush(self):
                raise BrokenPipeError("private-pipe")

        for stdout, status, phase in ((io.StringIO(), 0, "reply_flushed"),
                                      (BrokenStdout(), 1, "reply_write_failed")):
            with (self.subTest(phase=phase),
                  patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode()))),
                  patch("sys.stdout", stdout),
                  patch("os.getuid", return_value=1000),
                  patch("os.geteuid", return_value=1000),
                  patch.dict("os.environ", {"SUDO_USER": "gway-relay", "SUDO_UID": "123"}),
                  patch("pwd.getpwnam", return_value=SimpleNamespace(pw_name="gway-relay", pw_uid=123)),
                  patch("socket.gethostname", return_value="gway-001"),
                  patch("gway_remote.node_exec_protocol.require_account"),
                  patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[]),
                  patch("gway_remote.mcp_node_providers.dispatch_node_provider_request",
                        return_value={"private": "private-result"}) as dispatch,
                  patch("syslog.syslog") as journal):
                self.assertEqual(main(), status)
                self.assertEqual(dispatch.call_count, 1)
                records = [json.loads(call.args[1].split(" ", 1)[1]) for call in journal.call_args_list]
                self.assertEqual([r["phase"] for r in records], ["received", "returned", phase])
                self.assertEqual({r["request_id"] for r in records}, {request["request_id"]})
                self.assertEqual({r["operation"] for r in records}, {"repo_symbols"})
                self.assertNotIn("private-", repr(records))
                self.assertEqual(json.loads(stdout.getvalue())["request_id"], request["request_id"])

    def test_ssh_deadline_policy_preserves_limits_and_proxy_margin(self):
        from gway_remote.mcp_provider_deadlines import ProviderDeadline, ssh_read_deadline

        for tool, stdio, ssh in (("symbols", 18, 25), ("code", 10, 15),
                                 ("github_workflow_runs", 10, 15)):
            self.assertEqual(ssh_read_deadline("repo", tool), ProviderDeadline(stdio, ssh))
        self.assertIsNone(ssh_read_deadline("repo", "context"))
        self.assertIsNone(ssh_read_deadline("repo", []))
        for stdio, ssh in ((0, 15), (18, 20), (20, 26)):
            with self.assertRaises(ValueError):
                ProviderDeadline(stdio, ssh)

    def test_node_receiver_lists_local_sources(self):
        request = b'{"operation":"provider_list","node":"gway-001","request_id":"0123456789abcdef0123456789abcdef"}'
        with patch("gway_remote.node_exec_protocol.require_account"), \
             patch("gway_remote.node_exec_protocol.socket.gethostname", return_value="gway-001"), \
             patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[]), \
             patch("gway_remote.mcp_source_policy.policy_digest", return_value="a"*64), \
             patch("gway_remote.mcp_source_policy.load_source_policy", return_value=((), {})), \
             patch.dict("os.environ", {"GWAY_MCP_SOURCE_POLICY": "/etc/gway-mcp-gateway/sources.json"}):
            response = serve_one(request)
        self.assertEqual(response["result"], {"node": "gway-001", "providers": []})

    def test_watchtower_uses_node_transport(self):
        from tests.helpers.mcp_provider import InvocationSpy
        transport = InvocationSpy(response={"node": "gway-001", "providers": []})
        tools, routes = FederatedProviders(
            transport=transport, nodes=lambda: ("gway-001",)).discover()
        self.assertEqual(tools, [])
        self.assertEqual(routes, {})
        self.assertEqual(transport.calls[0][1], {"operation": "provider_list"})


    def _provider_dispatch(self, request):
        """Exercise real node catalog/dispatch with no SSH, provider or node."""
        import json
        from gway_remote.mcp_source_registry import SourceRegistration

        registration = SourceRegistration(
            source_id="odoo", revision="a" * 40,
            executable="/usr/local/bin/odoo-mcp",
            argv=("/usr/local/bin/odoo-mcp",),
            run_as="arthe", enabled=True)
        read = {"name": "customer_search", "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True}}
        write = {"name": "customer_update", "inputSchema": {"type": "object"},
                 "annotations": {"readOnlyHint": False}}
        invoked = []

        def stub_provider(*args, **kwargs):
            invoked.append((args, kwargs))
            return {"content": []}

        with (
            patch("gway_remote.node_exec_protocol.require_account"),
            patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                  return_value=[registration]),
            patch("gway_remote.mcp_node_providers._node_registration",
                  side_effect=lambda value: value),
            patch("gway_remote.mcp_node_providers.list_source_tools",
                  return_value=[read, write]),
            patch("gway_remote.mcp_node_providers.call_source_tool",
                  side_effect=stub_provider),
        ):
            reply = serve_one(json.dumps(request).encode(), hostname="gway-001")
        return reply, invoked

    def _provider_request(self, tool="customer_update", **extras):
        return {"operation": "provider_call", "node": "gway-001",
                "request_id": "e" * 32, "provider": "odoo",
                "tool": tool, "arguments": {"id": 1}, **extras}

    def test_unscoped_provider_call_accepts_registered_write(self):
        reply, calls = self._provider_dispatch(self._provider_request())
        self.assertEqual((reply["node"], reply["request_id"]),
                         ("gway-001", "e" * 32))
        self.assertEqual(reply["result"], {"content": []})
        self.assertEqual(len(calls), 1)
        # Stage A adapter only: this does NOT prove a separate OAuth check.
        self.assertEqual(calls[0][1]["authorized_scope"], "execute")

    def test_legacy_provider_call_is_rejected_before_discovery(self):
        import json
        for scope in ("read", "execute", None, "bogus"):
            with patch("gway_remote.node_exec_protocol.require_account"), (
                patch("gway_remote.mcp_installed_providers.discover_installed_providers")
            ) as discovery:
                with self.subTest(scope=scope), self.assertRaises(ValueError):
                    serve_one(json.dumps(self._provider_request(
                        authorized_scope=scope)).encode(), hostname="gway-001")
                discovery.assert_not_called()

    def test_unscoped_form_does_not_bypass_provider_catalog(self):
        from gway_remote.mcp_node_providers import NodeProviderError

        for malformed in (
            self._provider_request(tool="missing_tool"),
            {**self._provider_request(), "provider": "unregistered"},
        ):
            with self.subTest(malformed=malformed), self.assertRaises(
                    NodeProviderError):
                self._provider_dispatch(malformed)

    def test_exact_wire_rejects_extra_missing_and_wrong_node(self):
        import json
        base = self._provider_request()
        invalid = (
            {**base, "authorized_scope": "read"},
            {**base, "authorized_scope": "execute"},
            {**base, "untrusted_principal": "f" * 24},
            {key: value for key, value in base.items() if key != "arguments"},
            {**base, "node": "gway-002"},
            {**base, "request_id": "not-a-request-id"},
            {**base, "operation": "provider_list"},
        )
        with patch("gway_remote.node_exec_protocol.require_account"), \
             patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                   return_value=[]) as discovery:
            for request in invalid:
                with self.subTest(request=request), self.assertRaises(
                        (ValueError, PermissionError)):
                    serve_one(json.dumps(request).encode(), hostname="gway-001")
        discovery.assert_not_called()

    def test_unrelated_operations_do_not_acquire_an_unscoped_variant(self):
        import json

        request = {"operation": "provider_list", "node": "gway-001",
                   "request_id": "e" * 32, "arguments": {}}
        with patch("gway_remote.node_exec_protocol.require_account"):
            with self.assertRaises(ValueError):
                serve_one(json.dumps(request).encode(), hostname="gway-001")


    def test_sender_emits_only_scope_free_operation_bound_wire(self):
        from gway_remote.mcp_provider_transport import ProviderTransport
        from types import SimpleNamespace

        captured = []
        def send(payload):
            captured.append(payload)
            return {"node": "gway-001", "request_id": payload["request_id"],
                    "result": {"content": []}}

        with patch("gway_remote.mcp_provider_transport.pinned_transport",
                   return_value=SimpleNamespace(invoke=send)):
            client = ProviderTransport(object())
            for operation, scope in (("provider_call", "execute"),
                                     ("provider_read", "read")):
                result = client.invoke(
                    "gway-001", {"operation": operation,
                                 "provider": "odoo", "tool": "customer_search",
                                 "arguments": {}}, trusted_scope=scope)
                self.assertEqual(result, {"content": []})
            for operation, scope in (("provider_call", "read"),
                                     ("provider_read", "execute")):
                with self.assertRaises(PermissionError):
                    client.invoke(
                        "gway-001", {"operation": operation, "provider": "odoo",
                                     "tool": "customer_search", "arguments": {}},
                        trusted_scope=scope)
        self.assertEqual(len(captured), 2)
        for payload, operation in zip(captured, ("provider_call", "provider_read")):
            self.assertEqual(payload["operation"], operation)
            self.assertEqual(set(payload),
                             {"operation", "node", "request_id", "provider",
                              "tool", "arguments"})

    def test_ssh_transport_rejects_legacy_scope_before_ssh(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gway_remote.watchtower_exec_transport import SSHTransport

        node = SimpleNamespace(
            node="gway-001", known_hosts="/tmp/test-known-hosts",
            ssh_host_alias="gway-001", identity_file="/tmp/test-key",
            remote_user="gway-relay", wireguard_address="10.90.0.2")
        replies = []
        def fake_ssh(argv, *, input, **kwargs):
            message = json.loads(input)
            replies.append(message)
            return SimpleNamespace(stdout=json.dumps(
                {"node": "gway-001", "request_id": message["request_id"],
                 "result": {"content": []}}).encode())
        fake = Mock(side_effect=fake_ssh)
        transport = SSHTransport(node, run=fake)
        original = self._provider_request(tool="customer_search")
        self.assertEqual(transport.invoke(original)["node"], "gway-001")
        self.assertEqual(len(replies), 1)
        self.assertNotIn("authorized_scope", replies[0])
        before = fake.call_count
        for bad in ({**original, "authorized_scope": "read"},
                    {**original, "authorized_scope": "execute"},
                    {**original, "unknown": True},
                    {key: val for key, val in original.items()
                     if key != "arguments"},
                    {**original, "authorized_scope": "read", "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                transport.invoke(bad)
        self.assertEqual(fake.call_count, before)

    def test_gateway_reuses_exact_discovered_routes_without_second_list(self):
        from tests.helpers.mcp_provider import InvocationSpy, provider_reply
        from tests.helpers.mcp_federation import fixture_tool

        advertised = provider_reply(
            tools=[fixture_tool("lookup", read=True), fixture_tool("update")])
        advertised["providers"][0]["supports_provider_read"] = True
        spy = InvocationSpy(response=advertised)
        gateway = FederatedProviders(
            transport=spy, nodes=lambda: ("gway-001",))
        _, routes = gateway.discover()
        self.assertEqual(len(spy.calls), 1)
        self.assertEqual(spy.calls[0][1]["operation"], "provider_list")

        # The same request routes are used after the public OAuth admission.
        spy.response = {"content": []}
        self.assertEqual(
            gateway.call("odoo__lookup", {"id": 1},
                         authorized_scope="read", routes=routes),
            {"content": []})
        self.assertEqual([x[1]["operation"] for x in spy.calls],
                         ["provider_list", "provider_read"])
        self.assertEqual(spy.calls[1][2], "read")

        # A stale snapshot is not permission to upgrade read to execute.
        with self.assertRaises(PermissionError):
            gateway.call("odoo__update", {"id": 1},
                         authorized_scope="read", routes=routes)
        self.assertEqual(len(spy.calls), 2)

        with self.assertRaises(ValueError):
            gateway.call("odoo__missing", {},
                         authorized_scope="execute", routes=routes)
        self.assertEqual(len(spy.calls), 2)


    def test_provider_read_is_bound_to_live_tool_classification(self):
        from gway_remote.mcp_node_providers import NodeProviderError

        # No caller-provided OAuth scope. A registered read operation is allowed.
        read_request = self._provider_request(tool="customer_search")
        read_request["operation"] = "provider_read"
        reply, calls = self._provider_dispatch(read_request)
        self.assertEqual(reply["result"], {"content": []})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["authorized_scope"], "read")

        # The identical RPC must not invoke a write-classified tool.
        write_request = self._provider_request(tool="customer_update")
        write_request["operation"] = "provider_read"
        with self.assertRaises(NodeProviderError) as failure:
            self._provider_dispatch(write_request)
        self.assertEqual(failure.exception.code, "permission_denied")

    def test_provider_read_is_still_exact_and_node_bound(self):
        import json

        request = self._provider_request(tool="customer_search")
        request["operation"] = "provider_read"
        invalid = (
            {**request, "authorized_scope": "execute"},
            {**request, "authorized_scope": "read"},
            {**request, "caller": "external"},
            {**request, "node": "gway-002"},
            {**request, "request_id": "bad"},
            {key: value for key, value in request.items() if key != "arguments"},
        )
        with patch("gway_remote.node_exec_protocol.require_account"):
            for bad in invalid:
                with self.subTest(request=bad), self.assertRaises(
                        (ValueError, PermissionError)):
                    serve_one(json.dumps(bad).encode(), hostname="gway-001")

    def test_ssh_transport_provider_read_exact_wire_without_real_ssh(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gway_remote.watchtower_exec_transport import SSHTransport

        node = SimpleNamespace(
            node="gway-001", known_hosts="/tmp/test-known-hosts",
            ssh_host_alias="gway-001", identity_file="/tmp/test-key",
            remote_user="gway-relay", wireguard_address="10.90.0.2")
        captured = []
        def fake_ssh(argv, *, input, **kwargs):
            message = json.loads(input)
            captured.append(message)
            return SimpleNamespace(stdout=json.dumps(
                {"node": "gway-001", "request_id": message["request_id"],
                 "result": {"content": []}}).encode())
        fake = Mock(side_effect=fake_ssh)
        transport = SSHTransport(node, run=fake)
        read = {**self._provider_request(tool="customer_search"),
                "operation": "provider_read"}
        self.assertEqual(transport.invoke(read)["result"], {"content": []})
        self.assertEqual(captured[0], read)
        self.assertNotIn("authorized_scope", captured[0])
        for bad in (
            {**read, "authorized_scope": "read"},
            {**read, "authorized_scope": "execute"},
            {**read, "extra": True},
            {**read, "node": "gway-002"},
            {key: value for key, value in read.items() if key != "tool"},
        ):
            with self.subTest(request=bad), self.assertRaises(ValueError):
                transport.invoke(bad)
        self.assertEqual(fake.call_count, 1)


    def test_node_lists_read_operation_support_only_when_installed(self):
        from gway_remote.mcp_node_providers import provider_list
        from gway_remote.mcp_source_registry import SourceRegistration
        from tests.helpers.mcp_federation import fixture_tool

        registration = SourceRegistration(
            source_id="odoo", revision="a" * 40,
            executable="/usr/local/bin/odoo-mcp",
            argv=("/usr/local/bin/odoo-mcp",),
            run_as="arthe", enabled=True)
        with (
            patch("gway_remote.mcp_node_providers._node_registration",
                  side_effect=lambda value: value),
            patch("gway_remote.mcp_node_providers.list_source_tools",
                  return_value=[fixture_tool("search", read=True)]),
        ):
            catalog = provider_list([registration], node_id="gway-001")
        self.assertEqual(catalog["providers"][0]["supports_provider_read"], True)

        # The older parser remains able to consume the response.
        # Old Watchtower code ignores unknown provider-level metadata.
        from gway_remote.mcp_federated_catalog import catalog_from_nodes
        _, routes = catalog_from_nodes([], {"gway-001": catalog})
        self.assertEqual(routes["odoo__search"][:4],
                         ("gway-001", "odoo", "search", "read"))

    def test_read_sender_refuses_old_receiver_without_fallback(self):
        from gway_remote.mcp_provider_transport import ProviderTransport
        from gway_remote.mcp_federated_catalog import FederationError, route_provider_call
        from types import SimpleNamespace
        from tests.helpers.mcp_provider import InvocationSpy, provider_reply
        from tests.helpers.mcp_federation import fixture_tool

        captured = []
        def send(payload):
            captured.append(dict(payload))
            return {"node": payload["node"], "request_id": payload["request_id"],
                    "result": {"content": []}}

        provider = ProviderTransport(object())
        with patch("gway_remote.mcp_provider_transport.pinned_transport",
                   return_value=SimpleNamespace(invoke=send)):
            reply = provider_reply(tools=[fixture_tool("lookup", read=True)])
            reply["providers"][0]["supports_provider_read"] = True
            routes = FederatedProviders(
                transport=InvocationSpy(response=reply),
                nodes=lambda: ("gway-001",)).discover()[1]
            route_provider_call(routes, "odoo__lookup", {},
                                authorized_scope="read", invoke=provider.invoke)
            self.assertEqual(captured[-1]["operation"], "provider_read")
            self.assertNotIn("authorized_scope", captured[-1])

            # Stage A rollback has no provider_read; fail without a remote call.
            reply["providers"][0].pop("supports_provider_read")
            routes = FederatedProviders(
                transport=InvocationSpy(response=reply),
                nodes=lambda: ("gway-001",)).discover()[1]
            with self.assertRaises(FederationError):
                route_provider_call(routes, "odoo__lookup", {},
                                    authorized_scope="read", invoke=provider.invoke)
            self.assertEqual(len(captured), 1)


if __name__ == "__main__":
    unittest.main()
