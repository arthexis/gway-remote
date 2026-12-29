"""Offline integration exercise using the pinned worktrees documented in backend-deployment.md."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
NODE = "gway-001"


def pinned(path, revision):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()

    if git("rev-parse", "HEAD") != revision or git("status", "--porcelain"):
        raise ValueError("expected a clean pinned lab checkout")


def exercise():
    if not __debug__:
        raise RuntimeError("assertions required")
    pinned(ROOT.parent / "old1350", "8463712ebeb3b2ba366a5848fe2164755944c505")
    pinned(ROOT.parent / "pairmel", "ed105b488ee6646a307368ad770091f4cc6b921a")
    sys.path[:0] = [str(ROOT), str(ROOT.parent), str(ROOT.parent / "pairmel/src")]
    from gway_remote import mobile
    from gway_remote.mcp_source_registry import SourceRegistration
    from gway_remote.node_exec_protocol import serve_one
    from melquisedec import provider
    from old1350.gway_remote.mcp_provider_transport import ProviderTransport
    from old1350.gway_remote.watchtower_exec_transport import SSHTransport
    from old1350.gway_remote.mcp_gateway_federation import FederatedProviders

    pin = SimpleNamespace(node=NODE, known_hosts="/tmp/test-known-hosts", ssh_host_alias=NODE,
                          identity_file="/tmp/test-key", remote_user="gway-relay", wireguard_address="10.90.0.2")
    reg = SourceRegistration(source_id="liturgia", revision="ed105b488ee6646a307368ad770091f4cc6b921a",
                             executable="/usr/local/bin/liturgia-mcp", argv=("/usr/local/bin/liturgia-mcp",),
                             run_as="arthe", enabled=True)
    tools = provider.response(dict(id=1, jsonrpc="2.0", method="tools/list"))["result"]["tools"]

    def rpc(registration, tool, args, declaration, **options):
        assert options["authorized_scope"] == "read"
        if tool not in ("hours", "hours_coverage"):
            return {"content": [{"type": "text", "text": "{}"}]}
        return provider.response(dict(id=1, jsonrpc="2.0", method="tools/call",
                                      params=dict(name=tool, arguments=args)))["result"]

    def wire(argv, *, input, **kwargs):
        message = json.loads(input)
        assert "authorized_scope" not in message
        reply = serve_one(input, hostname=NODE, trusted_relay=True)
        assert reply["request_id"] == message["request_id"]
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode(), b"")

    transport = ProviderTransport(SSHTransport(pin, run=wire))
    federation = FederatedProviders(transport=transport, nodes=lambda: [NODE], canonical=True)
    with (patch("gway_remote.mobile_liturgia.discover_installed_providers", return_value=[reg]),
          patch("gway_remote.node_exec_protocol.require_account"),
          patch("gway_remote.mcp_installed_providers.discover_installed_providers", return_value=[reg]),
          patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda item: item),
          patch("gway_remote.mcp_node_providers.list_source_tools", return_value=tools),
          patch("gway_remote.mcp_node_providers.call_source_tool", side_effect=rpc) as called,
          patch.object(provider, "read_connection", side_effect=AssertionError),
          patch.object(provider.liturgy, "get", side_effect=AssertionError)):
        _, routes = federation.discover()
        assert len(routes) == 8
        for name in ("analytics", "books", "readings", "search", "translations", "verse"):
            federation.call("liturgia__" + name, {}, authorized_scope="read", routes=routes)
        assert called.call_count == 6

        for date, demo, status, variants in (
                ("2026-12-24", True, "synthetic", ["I"]), ("2026-12-25", True, "synthetic", ["II"]),
                ("2026-12-29", True, "unavailable", []), ("2026-12-25", False, "provider_disabled", []),
                (None, True, "synthetic", [])):
            tool = "hours" if date else "hours_coverage"
            args = dict(day=date, hour="vespers", demo=demo) if date else dict(demo=True)
            reply = federation.call("liturgia__" + tool, args, authorized_scope="read", routes=routes)
            direct = mobile.execute("liturgia-read", dict(tool=tool, arguments=args))
            assert json.loads(reply["content"][0]["text"]) == direct
            assert direct["status"] == status and [x["variant"] for x in direct.get("hours", [])] == variants

        for bad in (dict(demo=1), dict(day="2026-02-29", demo=True)):
            try:
                mobile.execute("liturgia-read", dict(tool="hours", arguments=bad))
            except ValueError:
                continue
            raise AssertionError("invalid arguments accepted")
        count = called.call_count
        for operation, scope in (("provider_call", "read"), ("provider_read", "execute")):
            try:
                transport.invoke(NODE, dict(operation=operation, provider="liturgia", tool="hours", arguments={}),
                                 trusted_scope=scope)
            except PermissionError:
                continue
            raise AssertionError("mismatched scope admitted")
        assert called.call_count == count


if __name__ == "__main__":
    exercise()
