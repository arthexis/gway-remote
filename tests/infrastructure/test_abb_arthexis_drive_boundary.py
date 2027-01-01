"""ABB admits exactly the private Drive source, no legacy or generic providers."""
import json
import unittest
from unittest.mock import Mock, patch


from gway_remote.mcp_federated_catalog import catalog_from_nodes, route_provider_call
from gway_remote.mcp_owner_bound_wire import make_payload
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_contract import (
    abb_provider_scope_allowed, abb_drive_registration,
    abb_provider_catalog_allowed, validate_abb_relay_request)
from gway_remote.node_exec_protocol import serve_one

NODE = "ocpp-abb-1"
REV = "b"*40
EXE = f"/opt/arthexis/releases/{REV}/source/scripts/drive-provider-bridge.py"


def registration(argv=(EXE,)):
    return SourceRegistration("arthexis", REV, EXE, argv, "ubuntu", True)


def declaration(name, read):
    return {"name": name, "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": read, "destructiveHint": False}}


def catalog(*tools):
    return {"provider": "arthexis", "node": NODE, "revision": REV,
            "status": "available", "supports_provider_read": True,
            "tools": list(tools)}


class AbbArthexisDriveBoundaryTests(unittest.TestCase):
    def test_provider_manifest_stays_pinned(self):
        assert abb_drive_registration(registration())
        publication = EXE.replace("/drive-", "/publications-")
        assert abb_drive_registration(SourceRegistration(
            "arthexis", REV, publication, (publication,), "ubuntu", True))
        assert not abb_drive_registration(SourceRegistration(
            "arthexis", REV, publication, (publication, "--other"), "ubuntu", True))
        assert not abb_drive_registration(registration((EXE, "--other")))

    def test_catalog_can_add_remove_and_rename_without_remote_changes(self):
        read = declaration("new_read", True)
        write = declaration("new_write", False)
        for provider in (catalog(read), catalog(read, write), catalog(write),
                         catalog(declaration("renamed", True)), catalog()):
            assert abb_provider_catalog_allowed(provider)
            tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [provider]}})
            assert {t["name"] for t in tools} == {
                "ocpp_abb_1_arthexis__" + t["name"] for t in provider["tools"]}
            assert len(routes) == len(provider["tools"])
        assert not abb_provider_catalog_allowed(catalog(read, read))
        assert not abb_provider_catalog_allowed(catalog({"name": "bad", "inputSchema": {}}))
        assert not abb_provider_catalog_allowed(catalog(declaration("bad/name", True)))
        assert not abb_provider_catalog_allowed({**catalog(read), "provider": "unapproved"})
        assert not abb_provider_catalog_allowed({**catalog(read), "supports_provider_read": False})

    def test_owner_transport_and_live_scope(self):
        name = "ocpp_abb_1_arthexis__new_write"
        _, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [
            catalog(declaration("new_read", True), declaration("new_write", False))]}})
        legacy, bound = Mock(), Mock(return_value={"ok": True})
        with self.assertRaises(PermissionError):
            route_provider_call(routes, name, {}, authorized_scope="read", invoke=legacy,
                                verified_principal="a"*24, invoke_principal=bound)
        with self.assertRaises(PermissionError):
            route_provider_call(routes, name, {}, authorized_scope="execute", invoke=legacy,
                                invoke_principal=bound)
        bound.assert_not_called()
        assert route_provider_call(routes, name, {}, authorized_scope="execute", invoke=legacy,
                                   verified_principal="a"*24, invoke_principal=bound) == {"ok": True}
        assert route_provider_call(routes, "ocpp_abb_1_arthexis__new_read", {}, authorized_scope="read",
                                   invoke=legacy, verified_principal="a"*24,
                                   invoke_principal=bound) == {"ok": True}
        legacy.assert_not_called()

    def test_relay_denies_unapproved_providers_and_legacy_wire(self):
        args = {"provider": "arthexis", "tool": "new_write", "arguments": {}}
        for op, provider, tool in (("provider_read", "arthexis", args["tool"]),
                                   ("provider_call", "arthexis", args["tool"]),
                                   ("provider_owner_execute", "ocpp", "charger_list"),
                                   ("provider_owner_execute", "odoo", "arbitrary"),
                                   ("provider_owner_execute", "arthexis", "bad/name")):
            with self.assertRaises(PermissionError):
                validate_abb_relay_request({**args, "operation": op, "provider": provider, "tool": tool})
        raw = make_payload(NODE, args, "execute", "a"*24, "c"*32)
        validate_abb_relay_request(raw)
        with patch("gway_remote.node_exec_protocol.require_account"), self.assertRaises(PermissionError):
            serve_one(json.dumps(raw).encode(), hostname=NODE)
        with patch("gway_remote.node_exec_protocol.require_account"), \
             patch("gway_remote.mcp_owner_bound_wire.reserve"), \
             patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                   return_value=(registration(), registration((EXE, "--other")))), \
             patch("gway_remote.mcp_node_providers.provider_call", return_value={"ok": True}) as call:
            assert serve_one(json.dumps(raw).encode(), hostname=NODE, trusted_relay=True)["result"] == {"ok": True}
            assert call.call_args.args == ((registration(),),)

    def test_receiver_rechecks_new_and_removed_tools(self):
        from gway_remote.mcp_node_providers import NodeProviderError
        args = {"provider": "arthexis", "tool": "new_write", "arguments": {}}
        raw = make_payload(NODE, args, "read", "a"*24, "c"*32)
        for tools in ([], [declaration("new_write", False)]):
            with patch("gway_remote.node_exec_protocol.require_account"), \
                 patch("gway_remote.mcp_owner_bound_wire.reserve"), \
                 patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                       return_value=(registration(),)), \
                 patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r), \
                 patch("gway_remote.mcp_node_providers.list_source_tools", return_value=tools), \
                 patch("gway_remote.mcp_node_providers.call_source_tool") as call:
                with self.assertRaises(NodeProviderError):
                    serve_one(json.dumps(raw).encode(), hostname=NODE, trusted_relay=True)
                call.assert_not_called()

    def test_deployment_keeps_database_private_and_drains_before_migration(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        socket_unit = (root / "deploy/abb/arthexis-drive.socket").read_text()
        instance = (root / "deploy/abb/arthexis-drive@.service").read_text()
        for unit in (socket_unit, instance):
            assert "PartOf=arthexis.service" in unit
            assert "BindsTo=arthexis.service" in unit
            assert "After=arthexis.service" in unit
            assert "ConditionPathExists=!/opt/arthexis/.activation-pending" in unit
        assert "ListenStream=/run/arthexis-drive.sock" in socket_unit
        assert "SocketMode=0660" in socket_unit
        assert "User=arthexis" in instance
        assert "ARTHEXIS_DATABASE_PATH=/var/lib/arthexis/db.sqlite3" in instance
        assert "RestrictAddressFamilies=AF_UNIX" in instance
        assert "drive_provider --private-socket" in instance
        playbook = (root / "deploy/abb/arthexis.yml").read_text()
        assert playbook.index("    - name: Execute guarded SQLite backup, migration and activation") < playbook.index("    - name: Reconcile Drive provider with the accepted release")
        staged = (root / "scripts/stage-abb-deployments.py").read_text()
        for name in ("arthexis-drive.yml", "arthexis-drive.socket", "arthexis-drive@.service"):
            assert name not in staged
        assert "arthexis-acquire.sh" in staged
        acquisition = (root / "deploy/abb/arthexis-acquire.sh").read_text()
        assert "prepare-production-bundle.sh" in acquisition
        assert "pip download" not in acquisition
        assert "deployment/production/application.lock" not in acquisition
        assert '! -L "$source/bootstrap/prepare-production-bundle.sh"' in acquisition
        assert '! -L "$source/deploy.sh"' in acquisition
        assert acquisition.index('! -L "$source/deploy.sh"') < acquisition.index('mkdir "$source/bundle"')
        assert '"$source/deploy.sh" install-local "$1" ocpp-abb-1' in acquisition

    def test_gateway_preserves_only_authenticated_drive_typed_results(self):
        from gway_remote.mcp_gateway_federation import federated_tool_result
        value = {"drive_id": "fixture", "sequence": 1}
        result = {"structuredContent": value, "isError": False,
                  "content": [{"type": "text", "text": json.dumps(value)}]}
        self.assertEqual(federated_tool_result(result, provider="arthexis"), result)
        self.assertNotEqual(federated_tool_result(result, provider="odoo"), result)
        error = {"content": [{"type": "text", "text": "Authority unavailable."}],
                 "isError": True}
        self.assertEqual(federated_tool_result(error, provider="arthexis"), error)
        for invalid in ({**result, "structuredContent": {}},
                        {**result, "isError": True}, {"content": []}):
            with self.assertRaises(ValueError):
                federated_tool_result(invalid, provider="arthexis")
