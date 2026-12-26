"""The private store belongs to the provider. Exercise the real MCP stdio boundary."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_protocol import serve_one
from gway_remote.watchtower_exec_transport import SSHTransport


PROVIDER = r'''
import json
from pathlib import Path
import sys

root = Path(__file__).parent
for raw in sys.stdin:
    request = json.loads(raw)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {"protocolVersion": request["params"]["protocolVersion"]}
    elif method == "tools/list":
        result = {"tools": [
            {"name": name, "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": name == "status", "destructiveHint": False}}
            for name in ("capture", "status")
        ]}
    elif method == "tools/call":
        receipt = root / "receipt"
        if request["params"]["name"] == "capture":
            try:
                data = json.loads((root / "inventory").read_text())
                value = data["item"] if "item" in data else data["releases"][data["head"]]["payload"]
                (root / "captured").write_text(value)
            except (KeyError, OSError, ValueError):
                receipt.write_text("failed")
            else:
                receipt.write_text("succeeded")
        state = receipt.read_text()
        result = {"content": [{"type": "text", "text": state}],
                  "isError": state == "failed", "structuredContent": {"state": state}}
    else:
        raise AssertionError(method)
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
'''


@unittest.skipIf(os.geteuid() == 0, "registered providers require a non-root account")
class CaptureContract(unittest.TestCase):
    def test_provider_private_migration_and_failure(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        script = root / "provider.py"
        script.write_text(PROVIDER)
        python = str(Path(sys.executable).resolve(strict=True))
        reg = SourceRegistration("fixture", "a"*40, python,
                                 (python, "-IB", str(script)), "fixture", True)
        history = root / "publication.pending"
        history.write_bytes(b"retained historical evidence")
        node = "gway-001"
        relay = ProviderTransport(object())

        def send(argv, *, input, **kwargs):
            self.assertEqual(argv[-1], "gway-exec-protocol-v1")
            reply = serve_one(input, hostname=node, trusted_relay=True)
            return SimpleNamespace(stdout=json.dumps(reply).encode())

        endpoint = SimpleNamespace(node=node, known_hosts=root/"hosts", ssh_host_alias=node,
                                   identity_file=root/"key", remote_user="fixture",
                                   wireguard_address="192.0.2.1")
        transport = SSHTransport(endpoint, run=send)

        def invoke(name, scope):
            return relay.invoke(node, dict(operation="provider_call" if scope == "execute" else "provider_read",
                                           provider="fixture", tool=name, arguments={}), trusted_scope=scope)

        with patch("gway_remote.node_exec_protocol.require_account"), \
             patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[reg]), \
             patch("gway_remote.mcp_provider_transport.pinned_transport", return_value=transport), \
             patch.dict(sys.modules, {"gway_remote.agentops_coordination": None}):
            from gway_remote.mcp_node_providers import NodeProviderError
            with self.assertRaisesRegex(NodeProviderError, "permission_denied"):
                invoke("capture", "read")
            self.assertFalse((root / "receipt").exists())
            for private, expected in [
                ({"item": "first"}, "first"),
                ({"head": "v2", "releases": {"v2": {"payload": "second"}}}, "second"),
                ({"head": "missing", "releases": {}}, None),
            ]:
                (root / "inventory").write_text(json.dumps(private))
                result = invoke("capture", "execute")
                status = invoke("status", "read")
                self.assertEqual(result, status)
                self.assertEqual(status["structuredContent"]["state"], "succeeded" if expected else "failed")
                self.assertIs(status["isError"], expected is None)
                self.assertEqual((root / "captured").read_text(), expected or "second")
                self.assertEqual(history.read_bytes(), b"retained historical evidence")
