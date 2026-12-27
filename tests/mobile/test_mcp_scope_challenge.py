"""Per-tool OAuth scope challenge over the real gateway HTTP boundary."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import Mock

from tests.helpers.mcp_http import mcp_call, bearer_post
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.watchtower_exec_transport import RequestLedger
from gway_remote.mcp_bearer_gateway import make_server, EXEC_TOOLS, NODE_TOOLS, scoped_tool, EXEC_SECURITY, READ_SECURITY
from gway_remote.watchtower_exec_failure_receipts import ExecutionStageError


class ExecuteScopeChallengeTests(unittest.TestCase):
    def test_tool_schemes_annotate_read_and_execute_separately(self):
        self.assertEqual({item["name"] for item in EXEC_TOOLS},
                         {"node_file_upload", "node_exec", "node_result", "node_cancel",
                          "node_deploy", "node_deploy_status", "node_exec_diagnostic", "node_metadata_set", "node_inspect"})
        for tool in EXEC_TOOLS:
            self.assertEqual(scoped_tool(tool, EXEC_SECURITY)["securitySchemes"],
                             [{"type": "oauth2", "scopes": ["gway:execute"]}])
            self.assertEqual(tool["_meta"]["securitySchemes"],
                             [{"type": "oauth2", "scopes": ["gway:execute"]}])
        for tool in NODE_TOOLS:
            self.assertEqual(scoped_tool(tool, READ_SECURITY)["securitySchemes"],
                             [{"type": "oauth2", "scopes": ["gway:read"]}])
            self.assertEqual(tool["_meta"]["securitySchemes"],
                             [{"type": "oauth2", "scopes": ["gway:read"]}])

    def test_initial_connection_requests_execute_and_read_only_still_available(self):
        with tempfile.TemporaryDirectory() as home:
            registry = BearerRegistry(Path(home) / "tokens.db")
            read_token = registry.issue()
            exec_token = registry.issue(scope="gway:execute", operator_approved=True)
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:19011/mcp", "backend-secret") as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port
                    body = mcp_call('node_list')
                    def send(token=None):
                        return bearer_post(endpoint, body, token)
                    with self.assertRaises(HTTPError) as missing:
                        urlopen(send(), timeout=3)
                    self.assertEqual(missing.exception.code, 401)
                    self.assertIn('scope="gway:execute"',
                                  missing.exception.headers["WWW-Authenticate"])
                    self.assertNotIn("insufficient_scope",
                                     missing.exception.headers["WWW-Authenticate"])
                    missing.exception.close()
                    # An operator's one execute credential works for all read
                    # operations; explicit read-only clients are unaffected.
                    for token in (read_token, exec_token):
                        with urlopen(send(token), timeout=3) as res:
                            self.assertEqual(res.status, 200)
                finally:
                    gateway.shutdown()
                    thread.join(timeout=3)

    def test_diagnostic_http_scope_and_principal_isolation(self):
        with tempfile.TemporaryDirectory() as home:
            registry = BearerRegistry(Path(home) / "tokens.db")
            read_token = registry.issue(scope="gway:feed-publish", operator_approved=True)
            owner = registry.issue(scope="gway:execute", operator_approved=True)
            other = registry.issue(scope="gway:execute", operator_approved=True)
            executor = Mock()
            executor.ledger = RequestLedger(Path(home) / "requests.sqlite3")
            executor.exec.side_effect = ExecutionStageError("pinned_transport")
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:19011/mcp", "backend-secret",
                             execution=executor) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port

                    def call(token, tool, arguments):
                        body = json.dumps({"jsonrpc": "2.0", "id": 1,
                            "method": "tools/call", "params": {
                                "name": tool, "arguments": arguments}}).encode()
                        req = Request(endpoint, body, {
                            "Authorization": "Bearer " + token,
                            "Content-Type": "application/json"}, method="POST")
                        with urlopen(req, timeout=3) as response:
                            return json.loads(response.read())["result"]

                    rid = "b" * 32
                    args = {"node": "gway-001", "command": "hostname", "request_id": rid}
                    self.assertTrue(call(owner, "node_exec", args)["isError"])
                    query = {"request_id": rid}
                    with self.assertRaises(HTTPError) as denied:
                        call(read_token, "node_exec_diagnostic", query)
                    self.assertEqual(denied.exception.code, 401)
                    denied.exception.close()
                    outsider = call(other, "node_exec_diagnostic", query)
                    self.assertEqual(json.loads(outsider["content"][0]["text"])["status"], "unknown")
                    own = call(owner, "node_exec_diagnostic", query)
                    self.assertEqual(json.loads(own["content"][0]["text"]),
                                     {"request_id": rid, "status": "failure",
                                      "stage": "pinned_transport"})
                    from datetime import datetime, timedelta, timezone
                    ledger = executor.ledger
                    ledger.reserve(**args, principal=BearerVerifier(registry.path).execution_principal(owner),
                                   host_key_sha256="f"*64, expires_at=(
                                       datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat())
                    ledger.claim_dispatch(rid)
                    ledger.record_result_state(rid, "succeeded")
                    updated = call(owner, "node_exec_diagnostic", query)
                    self.assertEqual(updated["_meta"]["gway/reconciliation"]["phase"], "terminal")
                    self.assertNotIn("gway/recovery", updated["_meta"])
                    self.assertEqual(json.loads(updated["content"][1]["text"]), updated["_meta"])
                    self.assertEqual(json.loads(own["content"][1]["text"]), own["_meta"])
                    self.assertNotIn("pinned_transport", json.dumps(outsider))
                    self.assertNotIn("gway/reconciliation",
                                     call(other, "node_exec_diagnostic", query).get("_meta", {}))
                    self.assertEqual(executor.exec.call_count, 1)
                    inspection = {"nodes": ["gway-001"], "sections": ["disk"]}
                    with self.assertRaises(HTTPError):
                        call(read_token, "node_inspect", inspection)
                    self.assertEqual(executor.exec.call_count, 1)
                    executor.exec.side_effect = lambda **kw: dict(
                        kw, status="succeeded", truncated=False,
                        stdout='{"disk":{"free_bytes":100,"total_bytes":200}}')
                    batch = call(owner, "node_inspect", inspection)
                    row = json.loads(batch["content"][0]["text"])["nodes"][0]
                    self.assertEqual(row["sections"]["disk"]["free_bytes"], 100)
                    self.assertNotIn("command", row)
                    self.assertEqual(executor.exec.call_args.kwargs["principal"],
                                     BearerVerifier(registry.path).execution_principal(owner))

                finally:
                    gateway.shutdown()
                    thread.join(timeout=3)

    def test_opaque_bridge_failure_does_not_poison_diagnostic(self):
        with tempfile.TemporaryDirectory() as home:
            registry = BearerRegistry(Path(home) / "tokens.db")
            token = registry.issue(scope="gway:execute", operator_approved=True)
            executor = Mock()
            executor.ledger = RequestLedger(Path(home) / "requests.sqlite3")
            executor.exec.side_effect = PermissionError("opaque backend")
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:19011/mcp", "backend-secret",
                             execution=executor) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = "http://127.0.0.1:%d/mcp" % gateway.server_port

                    def call(tool, args):
                        body = json.dumps({"jsonrpc": "2.0", "id": 1,
                            "method": "tools/call", "params": {
                                "name": tool, "arguments": args}}).encode()
                        req = Request(endpoint, body, {
                            "Authorization": "Bearer " + token,
                            "Content-Type": "application/json"}, method="POST")
                        with urlopen(req, timeout=3) as response:
                            return json.loads(response.read())["result"]

                    rid = "c" * 32
                    self.assertTrue(call("node_exec", {
                        "node": "gway-001", "command": "hostname",
                        "request_id": rid})["isError"])
                    receipt = call("node_exec_diagnostic", {"request_id": rid})
                    self.assertEqual(json.loads(receipt["content"][0]["text"]),
                                     {"request_id": rid, "status": "unknown"})
                    executor.exec.assert_called_once()
                finally:
                    gateway.shutdown()
                    thread.join(timeout=3)

    def test_restricted_bearer_is_denied_without_dispatch(self):
        with tempfile.TemporaryDirectory() as home:
            registry = BearerRegistry(Path(home) / "tokens.db")
            read_token = registry.issue(scope="gway:feed-publish", operator_approved=True)
            execute_token = registry.issue(scope="gway:execute", operator_approved=True)
            executor = Mock()
            executor.ledger = RequestLedger(Path(home) / "requests.sqlite3")
            executor.exec.return_value = {"request_id": "a" * 32, "node": "gway-001", "status": "dispatched"}
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                             "http://127.0.0.1:19011/mcp", "backend-secret",
                             execution=executor) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    url = "http://127.0.0.1:%d/mcp" % server.server_port
                    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "node_exec", "arguments": {
                            "node": "gway-001", "command": "hostname", "request_id": "a" * 32}}}).encode()
                    def request(token):
                        return Request(url, payload, {"Authorization": "Bearer " + token,
                                     "Content-Type": "application/json"}, method="POST")
                    with self.assertRaises(HTTPError) as denied:
                        urlopen(request(read_token), timeout=3)
                    self.assertEqual(denied.exception.code, 401)
                    self.assertNotIn(read_token, denied.exception.read().decode())
                    denied.exception.close()
                    executor.exec.assert_not_called()
                    with urlopen(request(execute_token), timeout=3) as accepted:
                        self.assertEqual(accepted.status, 200)
                    executor.exec.assert_called_once()
                finally:
                    server.shutdown()
                    thread.join(timeout=3)
