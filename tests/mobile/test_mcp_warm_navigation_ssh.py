"""Authorization and no-replay checks for the opt-in write SSH lane."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen

from gway_remote import mcp_warm_navigation_ssh as nav, mcp_warm_status_ssh as status
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import make_server
from gway_remote.mcp_gateway_federation import FederatedProviders
from gway_remote.watchtower_exec_transport import SSHTransport
from tests.helpers.mcp_http import bearer_post, mcp_call
from tests.test_mcp_multinode_federation import reply

NODE = SimpleNamespace(node="gway-001", known_hosts="/fixture/hosts", identity_file="/fixture/key",
                       ssh_host_alias="gway-001", remote_user="gway-relay",
                       wireguard_address="10.0.0.1")
ARGS = {"node": "gway-001", "key": "BACK"}
ROUTE = ("gway-001", "android", "key", "execute", True)
ROUTES = {"android__key": (*ROUTE, {"gway-001": ROUTE})}
PAYLOAD = {"node": "gway-001", "operation": "provider_call", "provider": "android",
           "tool": "key", "arguments": {"key": "BACK"}, "request_id": "e" * 32}


class NavigationWarmTransportTests(unittest.TestCase):
    def test_flag_requires_exact_route_and_binds_exact_key(self):
        def matches(*, name="android__key", args=ARGS, routes=ROUTES, scope="execute", **payload):
            with nav.navigation_scope(name, args, routes, authorized_scope=scope):
                return nav.applies(NODE, {**PAYLOAD, **payload})

        with patch.dict("os.environ", {nav._FLAG: "0"}):
            self.assertFalse(matches())
        with patch.dict("os.environ", {nav._FLAG: "1", status._FLAG: "1"}):
            self.assertTrue(matches())
            self.assertFalse(matches(scope="read"))
            self.assertFalse(matches(args={"key": "BACK"}))
            self.assertFalse(matches(args={**ARGS, "node": "gway-002"}))
            self.assertFalse(matches(args={**ARGS, "key": "ENTER"}))
            self.assertFalse(matches(args={**ARGS, "key": []}))
            self.assertFalse(matches(name="gway_001_android__key"))
            self.assertFalse(matches(routes={"android__key": ROUTE}))
            self.assertFalse(matches(routes={"android__key": (*ROUTE, {})}))
            self.assertFalse(matches(operation="provider_read"))
            self.assertFalse(matches(operation="provider_owner_execute"))
            self.assertFalse(matches(tool="scenario_run"))
            self.assertFalse(matches(arguments={"key": "HOME"}))
            self.assertFalse(matches(arguments={"key": "BACK", "extra": 1}))
            self.assertFalse(nav.applies(NODE, PAYLOAD))
            with status.status_scope():
                self.assertFalse(nav.applies(NODE, PAYLOAD))
            self.assertIsNot(nav._POOL, status._POOL)

    def test_write_transport_never_replays_after_uncertain_delivery(self):
        for error in (subprocess.TimeoutExpired("ssh", 1),
                      subprocess.CalledProcessError(255, "ssh")):
            with self.subTest(error=type(error)), patch.dict(
                    "os.environ", {nav._FLAG: "1"}), patch.object(nav, "run", side_effect=error) as warmed:
                fresh = Mock()
                transport = SSHTransport(NODE, run=fresh)
                with nav.navigation_scope("android__key", ARGS, ROUTES, authorized_scope="execute"):
                    with self.assertRaises(type(error)):
                        transport.invoke(PAYLOAD)
                warmed.assert_called_once()
                frame = json.loads(warmed.call_args.kwargs["input"])
                self.assertEqual(frame, PAYLOAD)
                self.assertTrue(warmed.call_args.kwargs["check"])
                fresh.assert_not_called()

    def test_scope_does_not_relax_transport_envelope_or_response_correlation(self):
        bad = {**PAYLOAD, "authorized_scope": "execute"}
        response = SimpleNamespace(stdout=json.dumps(
            {"node": "gway-001", "request_id": "f" * 32, "result": {}}).encode())
        with patch.dict("os.environ", {nav._FLAG: "1"}), patch.object(
                nav, "run", return_value=response) as warmed:
            with nav.navigation_scope("android__key", ARGS, ROUTES, authorized_scope="execute"):
                with self.assertRaisesRegex(ValueError, "unexpected transport arguments"):
                    SSHTransport(NODE).invoke(bad)
                warmed.assert_not_called()
                with self.assertRaisesRegex(ValueError, "incorrect node response identity"):
                    SSHTransport(NODE).invoke(PAYLOAD)
                warmed.assert_called_once()

    def test_gateway_admits_only_existing_execute_tokens_and_live_write_route(self):
        seen = []
        catalog_tool = {"name": "key", "inputSchema": {"type": "object"},
                        "annotations": {"readOnlyHint": False}}
        class Transport:
            def invoke(self, node, request, *, trusted_scope):
                if request["operation"] == "provider_list":
                    return reply(node, source="android", tools=[catalog_tool])
                seen.append((request, trusted_scope, nav.applies(NODE, {"node": node, **request})))
                return {"content": []}

        federation = FederatedProviders(transport=Transport(), nodes=lambda: ("gway-001",), canonical=True)
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {nav._FLAG: "1"}):
            registry = BearerRegistry(Path(directory) / "gateway.db")
            read = registry.issue(scope="gway:feed-publish", operator_approved=True)
            parent = registry.issue(scope="gway:execute", operator_approved=True)
            execute = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
            with make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                    "http://127.0.0.1:1/mcp", "fixture", federation=federation) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"http://127.0.0.1:{gateway.server_port}/mcp"
                    target = mcp_call("android__key", ARGS)
                    with self.assertRaises(HTTPError) as exc:
                        urlopen(bearer_post(url, target, read), timeout=3)
                    self.assertEqual(exc.exception.code, 401)
                    exc.exception.close()
                    self.assertEqual(seen, [])
                    with urlopen(bearer_post(url, target, execute), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(seen[-1][1:], ("execute", True))
                    with urlopen(bearer_post(url, mcp_call("android__key", {**ARGS, "key": "ENTER"}),
                                             execute), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(seen[-1][1:], ("execute", False))
                    catalog_tool["annotations"]["readOnlyHint"] = True
                    with urlopen(bearer_post(url, target, execute), timeout=3) as response:
                        self.assertEqual(response.status, 200)
                    self.assertEqual(seen[-1][1:], ("execute", False))
                finally:
                    gateway.shutdown()
                    thread.join()
