"""Loopback-only acceptance with synthetic providers."""
import json
from contextlib import redirect_stderr
import io
import subprocess
from pathlib import Path
from queue import Queue
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from gway_remote import mcp_bearer_gateway
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import make_server, effective_catalog, federated_source_status
from gway_remote.mcp_gateway_federation import FederatedProviders
from tests.helpers.mcp_http import bearer_post, mcp_call
from tests.test_mcp_multinode_federation import reply


def _timing_events():
    # The client can read the response before the handler's finally logs it.
    logged = Queue()
    emit = mcp_bearer_gateway._log_directed_routing_timing

    def recording(*args, **kwargs):
        emit(*args, **kwargs)
        logged.put(None)

    return patch.object(mcp_bearer_gateway, "_log_directed_routing_timing", recording), logged


class Transport:
    def __init__(self):
        self.sent = []
        self.probes = []
        self.offline = set()

    def invoke(self, node, request, *, trusted_scope):
        if request["operation"] == "provider_list":
            self.probes.append(node)
            if node in self.offline:
                raise TimeoutError("offline")
            return reply(node)
        self.sent.append((node, request, trusted_scope))
        if node in self.offline:
            raise TimeoutError("offline")
        return {"ok": True, "node": node}


class CanonicalHTTPTests(unittest.TestCase):
    def test_abb_provider_outage_is_not_an_authentication_failure(self):
        from gway_remote.mcp_provider_transport import ProviderUnavailable
        node = "ocpp-abb-1"
        lookup = "arthexis__arthexis_drive_issue_lookup"
        inspect = "arthexis__arthexis_drive_inspect"

        class ABBTransport:
            status = "provider_unavailable"
            forwarded = []
            def invoke(self, target, request, *, trusted_scope):
                if target != node or request["operation"] != "provider_list":
                    raise AssertionError("unexpected route")
                tools = [
                    {"name": name, "inputSchema": {"type": "object"},
                     "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False,
                                     "idempotentHint": True, "openWorldHint": False}}
                    for name, scope in {"arthexis_drive_issue_lookup": "execute", "arthexis_drive_inspect": "read"}.items()
                ]
                response = reply(node, source="arthexis", tools=tools)
                provider = response["providers"][0]
                if self.status != "available":
                    provider.update(status="unavailable", tools=[], error={
                        "provider": "arthexis", "code": self.status, "stage": "initialize",
                        "retryable": False})
                return response
            def invoke_principal(self, target, request, *, trusted_scope, verified_principal):
                self.forwarded.append((target, request["tool"], trusted_scope))
                if self.fail_on_call:
                    raise ProviderUnavailable(target, "f"*32, "provider_unavailable")
                return {"content": [{"type": "text", "text": "{}"}],
                        "structuredContent": {}, "isError": False}

        transport = ABBTransport()
        transport.fail_on_call = False
        federation = FederatedProviders(transport=transport, nodes=lambda: (node,), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue()
            restricted = registry.issue(scope="gway:feed-publish", operator_approved=True)
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    def call(name, args, token):
                        try:
                            with urlopen(bearer_post(endpoint, mcp_call(name, args), token),
                                         timeout=3) as response:
                                return response.status, json.loads(response.read())
                        except HTTPError as exc:
                            with exc:
                                body = exc.read()
                                return exc.code, json.loads(body) if body else None
                    # Cold outage: unknown tools cannot be classified as known.
                    self.assertEqual(call(lookup, {"node": node}, execute)[0], 403)
                    # Warm discovery records names, but must not route from history.
                    transport.status = "available"
                    federation.discover()
                    transport.status = "provider_unavailable"
                    self.assertEqual(call(lookup, {"node": node}, execute)[0], 503)
                    self.assertEqual(call(inspect, {"node": node}, read)[0], 503)
                    self.assertEqual(call(lookup, {"node": node}, restricted)[0], 401)
                    for name, args in ((lookup, {}), (lookup, {"node": "gway-001"}),
                                       ("arthexis__unknown_tool", {"node": node})):
                        self.assertEqual(call(name, args, execute)[0], 403)
                    transport.status = "permission_denied"
                    self.assertEqual(call(lookup, {"node": node}, execute)[0], 403)
                    transport.status = "provider_timeout"
                    self.assertEqual(call(lookup, {"node": node}, execute)[0], 503)
                    self.assertEqual(transport.forwarded, [])
                    # A fresh valid catalog recovers naturally, without stale dispatch.
                    transport.status = "available"
                    self.assertEqual(call(lookup, {"node": node}, execute)[0], 200)
                    self.assertEqual(transport.forwarded, [(node, "arthexis_drive_issue_lookup", "execute")])
                    # The provider may disappear between admission and dispatch.
                    transport.fail_on_call = True
                    stderr = io.StringIO()
                    with redirect_stderr(stderr):
                        status, body = call(lookup, {"node": node, "locator": "private-locator"}, execute)
                    self.assertEqual(status, 503)
                    self.assertEqual(body["error"]["code"], "federation_unavailable")
                    self.assertEqual(len(transport.forwarded), 2)
                    rows = [json.loads(line.split(" ", 1)[1]) for line in stderr.getvalue().splitlines()
                            if line.startswith("gway_mcp_federation_failure ")]
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0]["incident_id"], body["error"]["incident_id"])
                    self.assertEqual(rows[0]["relay_request_id"], "f"*32)
                    self.assertEqual(rows[0]["detail"], "provider_unavailable")
                    self.assertNotIn("private-locator", stderr.getvalue())
                    self.assertNotIn(execute, stderr.getvalue())
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_repo_discovery_outage_on_healthy_node_never_dispatches_cached_route(self):
        from gway_remote.mcp_provider_transport import ProviderUnavailable
        node, other = "gway-001", "gway-004"
        name = "repo__github_workflow_runs"
        arguments = {"repository": "arthexis/gway-remote", "limit": 5}
        transport = Transport()
        state = {"status": "available"}

        def invoke(target, request, *, trusted_scope):
            if request["operation"] in ("provider_list", "provider_select"):
                transport.probes.append(target)
                if target == other or state["status"] == "absent":
                    return {"node": target, "providers": []}
                data = reply(target, source="repo", tools=[
                    {"name": "github_workflow_runs", "inputSchema": {"type": "object"},
                     "annotations": {"readOnlyHint": True}},
                ])
                provider = data["providers"][0]
                provider["supports_provider_select"] = True
                if state["status"] != "available":
                    provider.update(status="unavailable", tools=[], error={
                        "provider": "repo", "code": state["status"],
                    })
                return data
            transport.sent.append((target, request, trusted_scope))
            if state["status"] == "provider_timeout":
                raise ProviderUnavailable(target, "a" * 32, "provider_timeout")
            return {"ok": True}

        with (patch.object(transport, "invoke", side_effect=invoke),
              tempfile.TemporaryDirectory() as directory):
            federation = FederatedProviders(transport=transport, nodes=lambda: (node, other),
                                           canonical=True)
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    def call(tool=name, args=arguments, bearer=token):
                        try:
                            with urlopen(bearer_post(endpoint, mcp_call(tool, args), bearer),
                                         timeout=3) as response:
                                return response.status, response.read()
                        except HTTPError as exc:
                            with exc:
                                return exc.code, exc.read()

                    self.assertEqual(call()[0], 200)
                    self.assertCountEqual(transport.probes, [node, other])
                    transport.sent.clear()
                    state["status"] = "provider_timeout"
                    for _ in range(2):
                        status, body = call()
                        self.assertEqual(status, 503)
                        self.assertEqual(json.loads(body)["error"]["code"], "federation_unavailable")
                    self.assertEqual(call(tool="repo__unknown")[0], 403)
                    self.assertEqual(call(bearer="bad")[0], 401)
                    self.assertEqual(transport.sent, [])
                    # Explicit bounded reads take the existing direct path.
                    state["status"] = "available"
                    transport.probes.clear()
                    self.assertEqual(call(args={**arguments, "node": node})[0], 200)
                    self.assertEqual(transport.probes, [])
                    self.assertEqual(call()[0], 200)
                    state["status"] = "provider_timeout"
                    known_name, (source, seen) = next(iter(federation._prior_provider_reads[node].items()))
                    federation._prior_provider_reads[node][known_name] = (source, seen - 301)
                    self.assertEqual(call()[0], 403)
                    for denied in ("permission_denied", "absent"):
                        state["status"] = "available"
                        self.assertEqual(call()[0], 200)
                        before = len(transport.sent)
                        state["status"] = denied
                        self.assertEqual(call()[0], 403)
                        state["status"] = "provider_timeout"
                        self.assertEqual(call()[0], 403)
                        self.assertEqual(len(transport.sent), before)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_repo_read_error_has_distinct_http_and_mcp_status(self):
        from gway_remote.mcp_provider_transport import ProviderUnavailable

        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001",), canonical=True)
        invoke = transport.invoke
        state = {"error": "provider_invalid_arguments"}

        def read(node, request, *, trusted_scope):
            invoke(node, request, trusted_scope=trusted_scope)
            if request["operation"] != "provider_read":
                return reply(node)
            if state["error"] == "permission_denied":
                raise PermissionError("private-denial")
            if state["error"] == "provider_unavailable":
                raise ProviderUnavailable(node, "a"*32, state["error"])
            return {"isError": True, "content": [{"type": "text",
                "text": json.dumps({"error": state["error"], "retryable": False})}]}

        with (patch.object(transport, "invoke", side_effect=read),
              tempfile.TemporaryDirectory() as directory):
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    payload = mcp_call("repo__github_workflow_runs", {
                        "node": "gway-001", "repository": "arthexis/gway-remote", "limit": 5})
                    for index, (error, status) in enumerate((
                            ("provider_invalid_arguments", 200),
                            ("github_http_403", 200),
                            ("provider_unavailable", 503),
                            ("permission_denied", 403)), start=1):
                        state["error"] = error
                        request = bearer_post(endpoint, payload, token)
                        if status == 200:
                            with urlopen(request, timeout=3) as response:
                                self.assertEqual(response.status, 200)
                                result = json.loads(response.read())["result"]
                                self.assertIs(result["isError"], True)
                                nested = json.loads(result["content"][0]["text"])
                                self.assertEqual(json.loads(nested["content"][0]["text"])["error"], error)
                        else:
                            with self.assertRaises(HTTPError) as caught:
                                urlopen(request, timeout=3)
                            with caught.exception as response:
                                self.assertEqual(response.code, status)
                                if status == 503:
                                    self.assertEqual(json.loads(response.read())["error"]["code"],
                                                     "federation_unavailable")
                                else:
                                    self.assertEqual(response.read(), b"")
                        self.assertEqual(len(transport.sent), index)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_transport_rejection_correlates_verified_route_without_retry(self):
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-004",), canonical=True)
        invoke = transport.invoke

        def fail_read(node, request, *, trusted_scope):
            result = invoke(node, request, trusted_scope=trusted_scope)
            if request["operation"] == "provider_read":
                raise subprocess.CalledProcessError(255, ["private-command"],
                                                    stderr=b"private-stderr")
            return result

        with tempfile.TemporaryDirectory() as directory, patch.object(
                transport, "invoke", side_effect=fail_read):
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    request = bearer_post(endpoint, mcp_call(
                        "agentops__status", {"node": "gway-004"}), token)
                    stderr = io.StringIO()
                    with redirect_stderr(stderr), self.assertRaises(HTTPError) as error:
                        urlopen(request, timeout=3)
                    with error.exception as response:
                        self.assertEqual(response.code, 403)
                        self.assertEqual(response.read(), b"")
                        request_id = response.headers["X-GWAY-Request-ID"]
                    self.assertEqual(len(transport.sent), 1)
                    logs = stderr.getvalue()
                    for private in (token, "private-command", "private-stderr"):
                        self.assertNotIn(private, logs)
                    row = next(json.loads(line.split(" ", 1)[1])
                               for line in logs.splitlines() if line.startswith("gway_mcp_rejection "))
                    self.assertEqual(row["request_id"], request_id)
                    self.assertEqual(row["reason_code"], "federated_transport_failure")
                    self.assertEqual(row["federation"], {
                        "stage": "forwarding", "detail": "ssh_exit", "operation": "other",
                        "ssh_exit_status": 255,
                        "tool": "agentops__status", "target_node": "gway-004",
                    })
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_reviewed_ssh_exit_requires_positive_reply_evidence_for_503(self):
        from types import SimpleNamespace
        from gway_remote.mcp_provider_transport import ProviderTransport
        from gway_remote.watchtower_exec_transport import SSHTransport

        node = SimpleNamespace(node="gway-001", known_hosts="/tmp/private-hosts",
                               ssh_host_alias="gway-001", identity_file="/tmp/private-key",
                               remote_user="gway-relay", wireguard_address="10.90.0.2")
        calls = []
        case = {"state": "correlated"}
        advertised = reply(node.node, source="repo", tools=[
            {"name": "symbols", "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": True}}])

        def run(argv, *, input, **kwargs):
            payload = json.loads(input)
            if payload["operation"] == "provider_list":
                return SimpleNamespace(stdout=json.dumps(
                    {"node": node.node, "request_id": payload["request_id"],
                     "result": advertised}).encode())
            self.assertEqual(payload["operation"], "provider_read")
            calls.append(payload)
            result = {"node": node.node, "request_id": payload["request_id"],
                      "result": {"private": "private-result"}}
            if case["state"] == "wrong_id":
                result["request_id"] = "0"*32
            output = (json.dumps(result) + "\n").encode()
            if case["state"] == "absent" or case["state"] == "authentication":
                output = b""
            stderr = (b"gway-relay@10.90.0.2: Permission denied (publickey)."
                      if case["state"] == "authentication" else b"private-stderr")
            if case["state"] == "success":
                return SimpleNamespace(stdout=output)
            raise subprocess.CalledProcessError(255, ["private-command"], output=output, stderr=stderr)

        federation = FederatedProviders(transport=ProviderTransport(SSHTransport(node, run=run)),
                                        nodes=lambda: (node.node,), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    for index, (state, status) in enumerate((
                            ("correlated", 503), ("wrong_id", 403), ("absent", 403),
                            ("authentication", 403), ("success", 200)), start=1):
                        case["state"] = state
                        logs = io.StringIO()
                        request = bearer_post(endpoint, mcp_call("repo__symbols",
                            {"node": node.node, "name": "private-symbol"}), token)
                        with redirect_stderr(logs):
                            if status == 200:
                                with urlopen(request, timeout=3) as response:
                                    self.assertEqual(response.status, 200)
                            else:
                                with self.assertRaises(HTTPError) as caught:
                                    urlopen(request, timeout=3)
                                with caught.exception as response:
                                    self.assertEqual(response.code, status)
                                    body = response.read()
                                    if status == 503:
                                        incident = json.loads(body)["error"]
                                        self.assertEqual(incident["code"], "federation_unavailable")
                                    else:
                                        self.assertEqual(body, b"")
                        self.assertEqual(len(calls), index)
                        if status == 503:
                            row = next(json.loads(line.split(" ", 1)[1])
                                       for line in logs.getvalue().splitlines()
                                       if line.startswith("gway_mcp_federation_failure "))
                            self.assertEqual(row["detail"], "ssh_reply_exit")
                            self.assertEqual(row["relay_request_id"], calls[-1]["request_id"])
                            self.assertEqual(row["incident_id"], incident["incident_id"])
                            self.assertEqual(row["reply_state"], "correlated_result")
                        for private in (token, "private-command", "private-stderr",
                                        "private-symbol", "private-result", "10.90.0.2"):
                            self.assertNotIn(private, logs.getvalue())
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_enabled_profile_logs_only_the_static_tool_and_phases(self):
        from gway_remote import mcp_perf_profile as perf
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001",), canonical=True)
        lines = Queue()
        finish = perf.finish

        def emit(*args):
            finish(*args, emit=lines.put)

        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"GWAY_MCP_PERF_PROFILE": "1", "GWAY_MCP_ROUTE_TIMING": "0"}), patch.object(
                perf, "finish", side_effect=emit):
            registry = BearerRegistry(Path(directory) / "gateway.db")
            bearer = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    with urlopen(bearer_post(endpoint, mcp_call("agentops__status", {"node": "gway-001"}),
                                             bearer), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    line = lines.get(timeout=3)
                    self.assertNotIn("gway-001", line)
                    self.assertNotIn(bearer, line)
                    row = json.loads(line[len(perf.PREFIX):])
                    self.assertEqual((row["tool"], row["outcome"], row["discovery_ms"]),
                                     ("agentops__status", "ok", 0))
                    self.assertIs(type(row["forwarding_ms"]), int)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_catalog_and_dispatch(self):
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        tools, projection = effective_catalog([], federation=federation)
        entries = {t["name"]: t for t in projection["tools"]}
        self.assertEqual(entries["agentops__status"]["nodes"], ["gway-001", "gway-004"])
        self.assertEqual(entries["agentops__status"]["required_scope"], "gway:read")
        self.assertTrue(entries["gway_004_agentops__status"]["legacy_alias"])
        self.assertIn("node", next(t for t in tools if t["name"] ==
            "agentops__submit")["inputSchema"]["required"])
        for source in federated_source_status(federation)["sources"]:
            self.assertEqual(source["tools"], ["agentops__status"])
            self.assertEqual(source["withheld_execute_count"], 1)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue()
            restricted = registry.issue(scope="gway:feed-publish", operator_approved=True)
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic",
                    federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    def call(name, args, token):
                        try:
                            with urlopen(bearer_post(endpoint, mcp_call(name, args), token),
                                         timeout=3) as response:
                                return response.status, json.loads(response.read())
                        except HTTPError as exc:
                            code = exc.code
                            exc.close()
                            return code, None
                    transport.probes.clear()
                    for token in (read, execute):
                        before = len(transport.sent)
                        self.assertEqual(call("agentops__status", {"node": "gway-001"}, token)[0], 200)
                        self.assertEqual(transport.probes, [])
                        self.assertEqual(transport.sent[before:], [("gway-001", {
                            "operation": "provider_read", "provider": "agentops",
                            "tool": "status", "arguments": {}}, "read")])
                    self.assertEqual(call("agentops__status", {"node": "gway-004"}, read)[0], 200)
                    self.assertEqual(transport.probes, ["gway-004"])
                    self.assertEqual(transport.sent[-1], ("gway-004", {
                        "operation": "provider_call", "provider": "agentops",
                        "tool": "status", "arguments": {}}, "execute"))
                    transport.probes.clear()
                    self.assertEqual(call("agentops__status", {}, read)[0], 200)
                    self.assertCountEqual(transport.probes, ["gway-001", "gway-004"])
                    self.assertEqual(transport.sent[-1][0], "gway-001")
                    self.assertEqual(call("gway_004_agentops__status", {}, read)[0], 200)
                    self.assertEqual(transport.sent[-1][0], "gway-004")
                    for name, args, token, code in (
                        ("gway_004_agentops__status", {"node": "gway-001"}, read, 403),
                        ("agentops__submit", {"node": "gway-004"}, restricted, 401),
                        ("agentops__submit", {}, execute, 403),
                        ("agentops__status", {"node": "unknown"}, read, 403)):
                        before = len(transport.sent)
                        self.assertEqual(call(name, args, token)[0], code)
                        self.assertEqual(len(transport.sent), before)
                    for node in ("unknown", None, ["gway-001"]):
                        transport.probes.clear()
                        self.assertEqual(call("agentops__status", {"node": node}, read)[0], 403)
                        self.assertEqual(transport.probes, [])
                    self.assertEqual(call("agentops__submit", {"node": "gway-004"}, execute)[0], 200)
                    self.assertEqual(transport.sent[-1][0], "gway-004")
                    transport.offline.add("gway-004")
                    before = len(transport.sent)
                    transport.probes.clear()
                    self.assertEqual(call("agentops__status", {"node": "gway-004"}, read)[0], 503)
                    self.assertEqual(transport.probes, ["gway-004", "gway-004"])
                    self.assertEqual(call("gway_004_agentops__status", {}, read)[0], 503)
                    self.assertEqual(call("agentops__submit", {"node": "gway-004"}, restricted)[0], 401)
                    self.assertEqual(call("agentops__submit", {"node": "gway-004"}, execute)[0], 503)
                    self.assertEqual(call("agentops__unknown", {"node": "gway-004"}, read)[0], 403)
                    self.assertEqual(call("gway_004_agentops__status", {"node": "gway-001"}, read)[0], 403)
                    self.assertEqual(len(transport.sent), before)
                    self.assertEqual(call("agentops__status", {"node": "gway-001"}, read)[0], 200)
                    transport.offline.clear()
                    self.assertEqual(call("agentops__status", {"node": "gway-004"}, read)[0], 200)
                    self.assertEqual(transport.sent[-1][0], "gway-004")
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_only_authorized_direct_http_route_enters_warm_scope(self):
        from types import SimpleNamespace

        from gway_remote import mcp_warm_status_ssh as warm
        transport = Transport()
        observed = []
        original = transport.invoke

        def capture(node, request, *, trusted_scope):
            observed.append(warm.applies(SimpleNamespace(node=node), {"node": node, **request}))
            return original(node, request, trusted_scope=trusted_scope)

        transport.invoke = capture
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {warm._FLAG: "1"}):
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"http://127.0.0.1:{gateway.server_port}/mcp"
                    direct = mcp_call("agentops__status", {"node": "gway-001"})
                    with self.assertRaises(HTTPError) as exc:
                        urlopen(bearer_post(url, direct, "invalid-fixture"), timeout=3)
                    exc.exception.close()
                    self.assertEqual(observed, [])
                    with urlopen(bearer_post(url, direct, token), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(observed, [True])
                    other = mcp_call("agentops__status", {"node": "gway-004"})
                    with urlopen(bearer_post(url, other, token), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(observed, [True, False, False])
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_directed_route_timings_are_opt_in_and_redacted(self):
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic",
                    federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                request = bearer_post(endpoint, mcp_call("agentops__status", {"node": "gway-001"}), token)
                stderr = io.StringIO()
                record_timing, logged = _timing_events()
                try:
                    with redirect_stderr(stderr), patch.dict("os.environ", GWAY_MCP_ROUTE_TIMING="0"):
                        with urlopen(request, timeout=3) as response:
                            self.assertEqual(response.status, 200)
                    self.assertNotIn("gway_mcp_directed_timing ", stderr.getvalue())
                    with (redirect_stderr(stderr), patch.dict("os.environ", GWAY_MCP_ROUTE_TIMING="1"),
                          record_timing):
                        transport.probes.clear()
                        with urlopen(request, timeout=3) as response:
                            self.assertEqual(response.status, 200)
                        logged.get(timeout=3)
                        self.assertEqual(transport.probes, [])
                        transport.offline.add("gway-001")
                        sent_before = len(transport.sent)
                        with self.assertRaises(HTTPError) as error:
                            urlopen(request, timeout=3)
                        self.assertEqual(error.exception.code, 503)
                        error.exception.close()
                        logged.get(timeout=3)
                        self.assertEqual(transport.probes, [])
                        self.assertEqual(len(transport.sent), sent_before + 1)
                    rows = [json.loads(line.split(" ", 1)[1]) for line in stderr.getvalue().splitlines()
                            if line.startswith("gway_mcp_directed_timing ")]
                    success, blocked = rows
                    self.assertEqual(set(success), {"discovery_ms", "forwarding_ms", "outcome"})
                    self.assertEqual(success["outcome"], "forwarded")
                    self.assertEqual(success["discovery_ms"], 0)
                    self.assertGreaterEqual(success["forwarding_ms"], 0)
                    self.assertEqual(blocked["outcome"], "forwarding_failed")
                    self.assertEqual(blocked["discovery_ms"], 0)
                    self.assertGreaterEqual(blocked["forwarding_ms"], 0)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_android_route_phase_log_is_opt_in_and_private(self):
        from gway_remote import android_path_timing as timing
        from gway_remote.mcp_android import TOOLS

        class AndroidTransport(Transport):
            def invoke(self, node, request, *, trusted_scope):
                if request["operation"] in ("provider_list", "provider_select"):
                    self.probes.append(node)
                    result = reply(node, source="android", tools=TOOLS)
                    result["providers"][0]["discovery_ms"] = 210
                    return result
                self.sent.append((node, request, trusted_scope))
                timing.record("usb_input_ms", 231)
                return {"content": [{"type": "text", "text": "{}"}]}

        transport = AndroidTransport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue()
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                stderr = io.StringIO()
                record_timing, logged = _timing_events()
                args = {"node": "gway-001", "key": "WAKEUP"}
                payload = mcp_call("android__key", args)
                try:
                    with redirect_stderr(stderr), patch.dict("os.environ", GWAY_MCP_ROUTE_TIMING="0"):
                        with urlopen(bearer_post(endpoint, payload, execute), timeout=3) as response:
                            self.assertNotIn("android_path", str(response.read()))
                    self.assertNotIn("gway_mcp_directed_timing ", stderr.getvalue())
                    with (redirect_stderr(stderr), patch.dict("os.environ", GWAY_MCP_ROUTE_TIMING="1"),
                          record_timing):
                        with urlopen(bearer_post(endpoint, payload, read), timeout=3) as response:
                            self.assertEqual(response.status, 200)
                            self.assertNotIn("usb_input_ms", str(response.read()))
                        logged.get(timeout=3)
                        self.assertEqual(len(transport.sent), 2)
                        with urlopen(bearer_post(endpoint, payload, execute), timeout=3) as response:
                            self.assertNotIn("usb_input_ms", str(response.read()))
                        logged.get(timeout=3)
                    logs = [line for line in stderr.getvalue().splitlines()
                            if line.startswith("gway_mcp_directed_timing ")]
                    migrated, success = [json.loads(line.split(" ", 1)[1]) for line in logs]
                    self.assertEqual(migrated["android_path"], success["android_path"])
                    self.assertEqual(success["android_path"], {
                        "kind": "navigation", "discovery_provider_ms": 210, "usb_input_ms": 231})
                    self.assertTrue(all("WAKEUP" not in line and "gway-001" not in line for line in logs))
                    self.assertEqual(transport.probes, ["gway-001"] * 3)
                    self.assertEqual(len(transport.sent), 3)
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_exact_android_status_uses_one_read_rpc_without_discovery_or_fallback(self):
        from gway_remote import android_path_timing as timing
        from gway_remote.mcp_android import TOOLS

        class AndroidTransport(Transport):
            def invoke(self, node, request, *, trusted_scope):
                if request["operation"] in ("provider_list", "provider_select"):
                    self.probes.append(node)
                    return reply(node, source="android", tools=TOOLS)
                self.sent.append((node, request, trusted_scope))
                if node in self.offline:
                    raise TimeoutError("offline")
                timing.record("node_dispatch_ms", 320)
                return {"content": [{"type": "text", "text": '{"usb":"authorized"}'}]}

        transport = AndroidTransport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue()
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                payload = mcp_call("android__status", {"node": "gway-001"})
                stderr = io.StringIO()
                record_timing, logged = _timing_events()
                try:
                    with (redirect_stderr(stderr), patch.dict("os.environ", GWAY_MCP_ROUTE_TIMING="1"),
                          record_timing, patch("gway_remote.mcp_warm_status_ssh.status_scope",
                                side_effect=AssertionError("wrong warm pool"))):
                        with self.assertRaises(HTTPError) as error:
                            urlopen(bearer_post(endpoint, payload, "bad-credential"), timeout=3)
                        self.assertEqual(error.exception.code, 401)
                        error.exception.close()
                        self.assertEqual((transport.sent, transport.probes), ([], []))
                        for token in (read, execute):
                            with urlopen(bearer_post(endpoint, payload, token), timeout=3) as response:
                                outer = json.loads(response.read())
                                result = json.loads(outer["result"]["content"][0]["text"])
                                self.assertIn("authorized", result["content"][0]["text"])
                            logged.get(timeout=3)
                        transport.offline.add("gway-001")
                        with self.assertRaises(HTTPError) as error:
                            urlopen(bearer_post(endpoint, payload, read), timeout=3)
                        self.assertEqual(error.exception.code, 503)
                        error.exception.close()
                        logged.get(timeout=3)
                    call = ("gway-001", {"operation": "provider_read", "provider": "android",
                                         "tool": "status", "arguments": {}}, "read")
                    self.assertEqual(transport.sent, [call] * 3)
                    self.assertEqual(transport.probes, [])
                    rows = [json.loads(line.split(" ", 1)[1]) for line in stderr.getvalue().splitlines()
                            if line.startswith("gway_mcp_directed_timing ")]
                    self.assertEqual([row["discovery_ms"] for row in rows], [0, 0, 0])
                    self.assertEqual(rows[0]["android_path"], {"kind": "status", "node_dispatch_ms": 320})
                    self.assertEqual(rows[-1]["outcome"], "forwarding_failed")
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_android_direct_allowlist_rejects_aliases_other_nodes_and_extras(self):
        from gway_remote.mcp_federated_catalog import FederationError

        transport = Transport()
        enrolled = FederatedProviders(transport=transport, nodes=lambda: ("gway-001", "gway-004"),
                                     canonical=True)
        exact = {"node": "gway-001"}
        self.assertTrue(enrolled.can_direct_android_status("android__status", exact))
        for name, args in (
            ("gway_001_android__status", exact), ("android__release_status", exact),
            ("android__key", {**exact, "key": "WAKEUP"}), ("android__status", {}),
            ("android__status", {"node": "gway-004"}), ("android__status", {**exact, "extra": True}),
        ):
            self.assertFalse(enrolled.can_direct_android_status(name, args))
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            self.assertFalse(enrolled.can_direct_android_status("android__status", exact))
            with self.assertRaises(PermissionError):
                enrolled.direct_android_status()
        absent = FederatedProviders(transport=transport, nodes=lambda: ("gway-004",), canonical=True)
        with self.assertRaises(FederationError):
            absent.direct_android_status()
        legacy = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",), canonical=False)
        self.assertFalse(legacy.can_direct_android_status("android__status", exact))
        self.assertEqual((transport.sent, transport.probes), ([], []))

    def test_exact_bounded_reads_skip_discovery_for_both_bearer_scopes(self):
        routes = (
            ("repo__github_workflow_status", "repo", {"repository": "arthexis/gway-remote", "run_id": 55}),
            ("repo__github_commit_checks", "repo", {"repository": "arthexis/gway-remote", "sha": "a" * 40}),
            ("repo__context", "repo", {"repository": "arthexis/gway-remote", "number": 928, "include_workflow_jobs": False}),
            ("repo__github_workflow_runs", "repo", {"repository": "arthexis/gway-remote", "limit": 5, "page": 1, "workflow_id": 379902233, "event": "pull_request"}),
            ("repo__github_branch_effective_rules", "repo", {"repository": "arthexis/gway-remote", "branch": "main"}),
            ("odoo__crm_opportunity_search", "odoo", {"limit": 3, "offset": 0, "query": "synthetic"}),
            ("agentops__issues", "agentops", {}),
            ("agentops__assignment_candidates", "agentops", {"limit": 25, "cursor": "next-page"}),
            ("android__release_status", "android", {}),
            ("odoo__crm_stage_list", "odoo", {"limit": 3}),
            ("odoo__quotation_search", "odoo", {"query": "Porsche", "limit": 1}),
        )
        transport = Transport()
        federation = FederatedProviders(transport=transport, nodes=lambda: ("gway-001",), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue()
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "synthetic", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                try:
                    for name, provider, args in routes:
                        payload = mcp_call(name, {"node": "gway-001", **args})
                        with self.assertRaises(HTTPError) as denied:
                            urlopen(bearer_post(endpoint, payload, "bad-credential"), timeout=3)
                        self.assertEqual(denied.exception.code, 401)
                        denied.exception.close()
                        before = len(transport.sent)
                        for token in (read, execute):
                            with urlopen(bearer_post(endpoint, payload, token), timeout=3) as response:
                                self.assertEqual(response.status, 200)
                                response.read()
                        self.assertEqual(transport.sent[before:], [("gway-001", {
                            "operation": "provider_read", "provider": provider,
                            "tool": name.split("__", 1)[1], "arguments": args,
                        }, "read")] * 2)
                    transport.offline.add("gway-001")
                    before = len(transport.sent)
                    with self.assertRaises(HTTPError) as failed:
                        urlopen(bearer_post(endpoint, payload, read), timeout=3)
                    self.assertEqual(failed.exception.code, 503)
                    failed.exception.close()
                    self.assertEqual(len(transport.sent), before + 1)
                    self.assertEqual(transport.probes, [])
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_alias_retirement(self):
        federation = FederatedProviders(transport=Transport(),
            nodes=lambda: ("gway-001", "gway-004"), canonical=True, legacy_aliases=False)
        tools, routes = federation.discover()
        self.assertEqual(set(routes), {"agentops__status", "agentops__submit"})
        self.assertEqual(len(tools), 2)
