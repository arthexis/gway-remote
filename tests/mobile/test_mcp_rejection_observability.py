"""No real provider, credentials or external network."""
import contextlib
import io
import json
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import make_server
from gway_remote.mcp_gateway_federation import FederatedProviders
from tests.helpers.mcp_http import bearer_post, mcp_call
from tests.mobile.test_mcp_canonical_routing_http import Transport


class RejectionObservabilityTests(unittest.TestCase):
    def test_rejection_correlation_and_redaction(self):
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "backend-secret-sentinel",
                    federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                log = io.StringIO()
                endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port

                def call(name, args, origin=False):
                    req = bearer_post(endpoint, mcp_call(name, args), token)
                    req.add_header("X-Gway-Request-ID", "untrusted-id-sentinel")
                    if origin:
                        req.add_header("Origin", "https://origin-sentinel.invalid")
                    try:
                        with urlopen(req, timeout=5):
                            raise AssertionError("unexpected successful dispatch")
                    except HTTPError as exc:
                        with exc:
                            return exc.code, exc.headers["X-Gway-Request-ID"]

                try:
                    with contextlib.redirect_stderr(log):
                        first = call("agentops__status", {}, True)
                        second = call("agentops__submit", {"node": "gway-004"})
                        with ThreadPoolExecutor(max_workers=4) as pool:
                            rest = list(pool.map(lambda _: call("agentops__status",
                                {"node": "unknown-sentinel"}), range(4)))
                    assert first[0] == 403
                    assert second[0] == 401
                    assert all(code == 403 for code, _ in rest)
                    ids = [rid for _, rid in [first, second, *rest]]
                    assert len(set(ids)) == 6
                    assert all(re.fullmatch(r"[0-9a-f]{32}", rid) for rid in ids)
                    lines = [json.loads(line.split(" ", 1)[1])
                             for line in log.getvalue().splitlines()
                             if line.startswith("gway_mcp_rejection ")]
                    assert len(lines) == 6
                    by_id = {row["request_id"]: row for row in lines}
                    assert set(by_id) == set(ids)
                    assert by_id[first[1]]["reason_code"] == "origin_header"
                    assert by_id[second[1]]["reason_code"] == "insufficient_scope"
                    for code, rid in [first, second, *rest]:
                        assert by_id[rid]["http_status"] == code
                        assert by_id[rid]["route"] == "mcp"
                        assert by_id[rid]["origin"] == "watchtower_gateway"
                        expected_keys = {"request_id", "http_status",
                            "route", "origin", "reason_code"}
                        if rid in {item[1] for item in rest}:
                            expected_keys.add("federation")
                            assert by_id[rid]["federation"] == {
                                "stage": "discovery", "detail": "unknown_node", "operation": "other"}
                        assert set(by_id[rid]) == expected_keys
                    for secret in (token, "backend-secret-sentinel", "unknown-sentinel",
                                   "origin-sentinel", "untrusted-id-sentinel"):
                        assert secret not in log.getvalue()
                    assert not transport.sent
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_federation_rejection_stages_and_redaction(self):
        from unittest.mock import patch
        from gway_remote.mcp_federated_catalog import FederationError
        transport = Transport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "backend-secret-sentinel",
                    federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = f"http://127.0.0.1:{gateway.server_port}/mcp"
                log = io.StringIO()
                def denied(name, args):
                    req = bearer_post(endpoint, mcp_call(name, args), token)
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(req, timeout=5)
                    with caught.exception as error:
                        self.assertEqual(error.code, 403)
                        self.assertEqual(error.read(), b"")
                        return error.headers["X-Gway-Request-ID"]
                try:
                    with contextlib.redirect_stderr(log):
                        with patch.object(federation, "discover_for_call",
                                side_effect=FederationError("incompatible_tool_contract")):
                            one = denied("gway_002_ocpp__charger_list", {"node": "gway-004"})
                        with patch.object(federation, "call",
                                side_effect=ValueError("private-exception-sentinel")) as forward:
                            two = denied("agentops__status", {"node": "gway-004",
                                                              "private_arg": "private-argument-sentinel"})
                            self.assertEqual(forward.call_count, 1)
                        with patch.object(federation, "discover_for_call",
                                side_effect=FederationError("private-exception-sentinel")):
                            three = denied("gway_005_ocpp__charger_list", {"node": "private-node-sentinel"})
                            four = denied("private_provider__private_tool_sentinel", {"node": {"private-node": True}})
                    entries = {row["request_id"]: row["federation"]
                               for row in (json.loads(line.split(" ", 1)[1])
                                   for line in log.getvalue().splitlines()
                                   if line.startswith("gway_mcp_rejection "))}
                    self.assertEqual(entries[one], {"stage": "discovery",
                        "detail": "incompatible_tool_contract",
                        "operation": "gway_002_ocpp__charger_list", "target_node": "gway-004"})
                    self.assertEqual(entries[two], {"stage": "forwarding",
                        "detail": "value_error", "operation": "other",
                        "tool": "agentops__status", "target_node": "gway-004"})
                    self.assertEqual(entries[three], {"stage": "discovery",
                        "detail": "federation_error", "operation": "gway_005_ocpp__charger_list"})
                    self.assertEqual(entries[four], {"stage": "discovery",
                        "detail": "invalid_node_argument", "operation": "other"})
                    for value in ("private-exception-sentinel", "private-node-sentinel",
                                  "private_argument", "private-argument-sentinel", "private_tool_sentinel"):
                        self.assertNotIn(value, log.getvalue())
                    self.assertNotIn(token, log.getvalue())
                    self.assertEqual(transport.sent, [])
                finally:
                    gateway.shutdown()
                    thread.join()

    def test_catalog_502_preserves_error_response_and_identifies_the_stage(self):
        from unittest.mock import patch
        from gway_remote.mcp_federated_catalog import FederationError
        from tests.test_mcp_multinode_federation import reply

        class Upstream(io.BytesIO):
            status = 200
            headers = {}

        class ConflictingTransport(Transport):
            def invoke(self, node, request, *, trusted_scope):
                result = super().invoke(node, request, trusted_scope=trusted_scope)
                if node == "gway-004" and request["operation"] == "provider_list":
                    result = reply(node)
                    tool = result["providers"][0]["tools"][0]
                    tool["inputSchema"]["properties"] = {
                        "private-schema-sentinel": {"type": "string"},
                    }
                    tool["annotations"]["title"] = "private-annotation-sentinel"
                return result

        transport = ConflictingTransport()
        federation = FederatedProviders(transport=transport,
            nodes=lambda: ("gway-001", "gway-004"), canonical=True)
        with tempfile.TemporaryDirectory() as directory:
            registry = BearerRegistry(Path(directory) / "gateway.db")
            token = registry.issue()
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "backend-secret-sentinel",
                    federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                endpoint = f"http://127.0.0.1:{gateway.server_port}/mcp"
                log = io.StringIO()
                expected = {}

                def call(payload, stage, detail, **extra):
                    req = bearer_post(endpoint, payload, token)
                    req.add_header("X-Gway-Incident-ID", "private-header-sentinel")
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(req, timeout=5)
                    with ctx.exception as exc:
                        self.assertEqual(exc.code, 502)
                        incident = exc.headers["X-Gway-Incident-ID"]
                        self.assertRegex(incident, r"^[a-f0-9]{24}$")
                        self.assertEqual(json.load(exc), {
                            "error": {"code": "gateway_internal_error", "incident_id": incident},
                        })
                        expected[incident] = {"incident_id": incident, "stage": stage,
                                              "detail": detail, **extra}

                listing = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
                try:
                    with contextlib.redirect_stderr(log):
                        backend_error = HTTPError("private-url-sentinel", 503,
                                                  "private-error-sentinel", {}, None)
                        with patch.object(gateway.opener, "open", side_effect=backend_error):
                            call(listing, "backend_status", "unspecified", upstream_status=503)
                        with patch.object(gateway.opener, "open",
                                          return_value=Upstream(b"private-reply-sentinel")):
                            call(listing, "backend_decode", "json_decode_error")
                        with patch.object(gateway.opener, "open",
                                          side_effect=lambda *a, **kw: Upstream(b'{"result":{"tools":[]}}')):
                            with self.assertLogs("gway_remote.mcp_gateway_federation", level="WARNING") as logs:
                                with urlopen(bearer_post(endpoint, listing, token), timeout=5) as resp:
                                    self.assertEqual(resp.status, 200)
                                    names = {tool["name"] for tool in json.load(resp)["result"]["tools"]}
                                with urlopen(bearer_post(endpoint, mcp_call("mcp_source_status", {}), token),
                                             timeout=5) as resp:
                                    self.assertEqual(resp.status, 200)
                            self.assertIn("agentops__submit", names)
                            self.assertNotIn("agentops__status", names)
                            self.assertNotIn("gway_004_agentops__status", names)
                            self.assertIn("withheld_count=1", " ".join(logs.output))
                            self.assertNotIn("private-", " ".join(logs.output))
                            with self.assertRaisesRegex(FederationError, "incompatible_tool_contract"):
                                federation.discover_for_call("agentops__status")
                            for name, arguments, status in (
                                ("agentops__status", {}, 403),
                                ("agentops__submit", {"node": "gway-004"}, 401),
                                ("agentops__status", {"node": "unknown"}, 403),
                            ):
                                with self.assertRaises(HTTPError) as denied:
                                    urlopen(bearer_post(endpoint, mcp_call(name, arguments), token),
                                            timeout=5)
                                with denied.exception as error:
                                    self.assertEqual(error.code, status)
                            self.assertEqual(transport.sent, [])
                            with urlopen(bearer_post(endpoint, mcp_call("agentops__status",
                                    {"node": "gway-004"}), token), timeout=5) as resp:
                                self.assertEqual(resp.status, 200)
                            self.assertEqual(transport.sent, [("gway-004", {
                                "operation": "provider_read", "provider": "agentops",
                                "tool": "status", "arguments": {}}, "read")])
                            transport.sent.clear()
                            with patch.object(federation, "discover_catalog",
                                              side_effect=federation.discover):
                                call(listing, "catalog_compose", "incompatible_tool_contract",
                                     tool="agentops__status", nodes=["gway-001", "gway-004"],
                                     fields=["inputSchema", "annotations"])
                                call(mcp_call("mcp_source_status", {}),
                                     "source_discovery", "incompatible_tool_contract",
                                     tool="agentops__status", nodes=["gway-001", "gway-004"],
                                     fields=["inputSchema", "annotations"])
                        with patch.object(federation, "discover_catalog",
                                          side_effect=FederationError("private-exception-sentinel")), \
                             patch.object(gateway.opener, "open") as opened:
                            call(mcp_call("mcp_source_status", {}),
                                 "source_discovery", "federation_error")
                            opened.assert_not_called()
                    entries = [json.loads(line.split(" ", 1)[1])
                               for line in log.getvalue().splitlines()
                               if line.startswith("gway_mcp_catalog_failure ")]
                    self.assertEqual(len(entries), 5)
                    self.assertEqual(transport.sent, [])
                    self.assertEqual({row["incident_id"]: row for row in entries}, expected)
                    for value in (token, "backend-secret-sentinel", "private-"):
                        self.assertNotIn(value, log.getvalue())
                finally:
                    gateway.shutdown()
                    thread.join()
