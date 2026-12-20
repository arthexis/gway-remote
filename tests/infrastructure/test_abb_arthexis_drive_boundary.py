"""ABB admits exactly the private Drive source, no legacy or generic providers."""
import json
import unittest
from unittest.mock import Mock, patch


from gway_remote.mcp_federated_catalog import catalog_from_nodes, route_provider_call
from gway_remote.mcp_owner_bound_wire import make_payload
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_contract import (ABB_DRIVE_SCOPES, ABB_ARTHEXIS_SCOPES, ABB_ARTHEXIS_PRODUCT_SCOPES, ABB_ARTHEXIS_WEBHOOK_SCOPES, ABB_ARTHEXIS_FINANCIAL_SCOPES, ABB_ARTHEXIS_DEPENDENCY_SCOPES, abb_drive_allowed, abb_drive_registration,
    abb_provider_catalog_allowed, validate_abb_relay_request)
from gway_remote.node_exec_protocol import serve_one
from gway_remote.node_exec_contract import ABB_ARTHEXIS_CURRENT_SCOPES, ABB_ARTHEXIS_OBSERVATION_SCOPES, ABB_ARTHEXIS_RELEASE_TRAIN_SCOPES, ABB_ARTHEXIS_ISSUE_DRIVE_SCOPES, ABB_ARTHEXIS_TRAIN_CATALOG, ABB_ARTHEXIS_OBSERVATION_CATALOG, ABB_ARTHEXIS_TRAIN_SETUP_SCOPES, ABB_ARTHEXIS_TRAIN_SETUP_CATALOG, ABB_ARTHEXIS_BROWSER_AUTH_SCOPES

NODE = "ocpp-abb-1"
REV = "b"*40
EXE = f"/opt/arthexis/releases/{REV}/source/scripts/drive-provider-bridge.py"


def registration(argv=(EXE,)):
    return SourceRegistration("arthexis", REV, EXE, argv, "ubuntu", True)


def catalog():
    return {"provider": "arthexis", "node": NODE, "revision": REV, "status": "available",
            "supports_provider_read": True, "tools": [
                {"name": name, "inputSchema": {"type": "object"},
                 "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False}}
                for name, scope in ABB_DRIVE_SCOPES.items()]}


class AbbArthexisDriveBoundaryTests(unittest.TestCase):
    def test_exact_catalog_and_manifest(self):
        assert abb_drive_registration(registration())
        assert not abb_drive_registration(registration((EXE, "--other")))
        good = catalog()
        assert abb_provider_catalog_allowed(good)
        tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [good]}})
        assert len(tools) == 7
        name = "ocpp_abb_1_arthexis__arthexis_drive_prepare"
        legacy, bound = Mock(), Mock(return_value={"ok": True})
        assert route_provider_call(routes, name, {}, authorized_scope="execute", invoke=legacy,
                                   verified_principal="a"*24, invoke_principal=bound) == {"ok": True}
        legacy.assert_not_called()
        good["tools"][0]["annotations"]["readOnlyHint"] = False
        assert not abb_provider_catalog_allowed(good)
        assert not catalog_from_nodes((), {NODE: {"node": NODE, "providers": [good]}})[0]


    def test_financial_catalog_is_exact_and_rolling_compatible(self):
        name = "arthexis_financial_evidence_review"
        old = catalog()
        assert abb_provider_catalog_allowed(old)
        new = catalog()
        tool = {"name": name, "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True, "destructiveHint": False}}
        new["tools"].append(tool)
        assert len(ABB_ARTHEXIS_FINANCIAL_SCOPES) == 9 and abb_provider_catalog_allowed(new)
        assert abb_drive_allowed("arthexis", name, "read")
        assert not abb_drive_allowed("odoo", name, "read")
        assert not abb_drive_allowed("arthexis", "arbitrary", "read")
        tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [new]}})
        assert len(tools) == 8
        verified = {"name": "arthexis_financial_evidence_verify", "inputSchema": {"type": "object"},
                    "annotations": {"readOnlyHint": False, "destructiveHint": False}}
        full = {**new, "tools": [*new["tools"], verified]}
        assert abb_provider_catalog_allowed(full)
        assert abb_drive_allowed("arthexis", verified["name"], "execute")
        assert not abb_drive_allowed("arthexis", verified["name"], "read")
        verified["annotations"]["readOnlyHint"] = True
        assert not abb_provider_catalog_allowed(full)
        bound = Mock(return_value={"ok": True})
        legacy = Mock()
        assert route_provider_call(routes, "ocpp_abb_1_arthexis__" + name, {},
                                   authorized_scope="read", invoke=legacy,
                                   verified_principal="a"*24, invoke_principal=bound) == {"ok": True}
        legacy.assert_not_called()
        tool["annotations"]["readOnlyHint"] = False
        assert not abb_provider_catalog_allowed(new)
        tool["annotations"]["readOnlyHint"] = True
        new["tools"].pop(0)
        assert not abb_provider_catalog_allowed(new)
        new["tools"].append(tool)
        assert not abb_provider_catalog_allowed(new)

    def test_dependency_catalog_and_scope(self):
        full = catalog()
        for name, scope in ABB_ARTHEXIS_PRODUCT_SCOPES.items():
            if name not in ABB_DRIVE_SCOPES:
                full["tools"].append({"name": name, "inputSchema": {"type": "object"},
                    "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False}})
        assert len(full["tools"]) == 17 and abb_provider_catalog_allowed(full)
        tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [full]}})
        assert len(tools) == 17
        for name, scope in ABB_ARTHEXIS_DEPENDENCY_SCOPES.items():
            assert abb_drive_allowed("arthexis", name, "execute")
            assert abb_drive_allowed("arthexis", name, "read") == (scope == "read")
            validate_abb_relay_request({"operation": "provider_owner_" + scope,
                "provider": "arthexis", "tool": name, "arguments": {}})
            if scope == "execute":
                with self.assertRaises(PermissionError):
                    validate_abb_relay_request({"operation": "provider_owner_read",
                        "provider": "arthexis", "tool": name, "arguments": {}})
        capture = next(t for t in full["tools"] if t["name"] == "arthexis_dependency_capture")
        capture["annotations"]["readOnlyHint"] = True
        assert not abb_provider_catalog_allowed(full)
        capture["annotations"]["readOnlyHint"] = False
        assert not abb_provider_catalog_allowed({**full, "tools": full["tools"][:-1]})
        assert not abb_provider_catalog_allowed({**full, "tools": full["tools"] + [capture]})
        assert not abb_drive_allowed("arthexis", "arthexis_dependency_delete", "execute")

    def test_webhook_catalog_exact_owner_bound_scopes(self):
        full = catalog()
        full["tools"] = [
            {"name": name, "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}}
            for name, scope in ABB_ARTHEXIS_SCOPES.items()]
        self.assertEqual(len(full["tools"]), 20)
        self.assertTrue(abb_provider_catalog_allowed(full))
        tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [full]}})
        self.assertEqual(len(tools), 20)
        for name, scope in ABB_ARTHEXIS_WEBHOOK_SCOPES.items():
            route = "ocpp_abb_1_arthexis__" + name
            self.assertEqual(routes[route][3], scope)
            self.assertEqual(abb_drive_allowed("arthexis", name, "read"), scope == "read")
            validate_abb_relay_request({"operation": "provider_owner_" + scope,
                "provider": "arthexis", "tool": name, "arguments": {}})
            if scope == "execute":
                with self.assertRaises(PermissionError):
                    route_provider_call(routes, route, {}, authorized_scope="read", invoke=Mock())
            tool = next(t for t in full["tools"] if t["name"] == name)
            for key in tool["annotations"]:
                original = tool["annotations"][key]
                tool["annotations"][key] = not original
                self.assertFalse(abb_provider_catalog_allowed(full))
                tool["annotations"][key] = original
        self.assertFalse(abb_provider_catalog_allowed({**full, "tools": full["tools"][:-1]}))
        self.assertFalse(abb_provider_catalog_allowed({**full, "tools": full["tools"] + [full["tools"][-1]]}))
        self.assertFalse(abb_drive_allowed("arthexis", "arthexis_webhook_rotate", "execute"))

    def test_release_train_catalog_exact_owner_bound_scopes(self):
        full = catalog()
        full["tools"] = [
            {"name": name, "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}}
            for name, scope in ABB_ARTHEXIS_CURRENT_SCOPES.items()]
        self.assertEqual(len(full["tools"]), 38)
        self.assertTrue(abb_provider_catalog_allowed(full))
        tools, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [full]}})
        self.assertEqual(len(tools), 38)
        for name, scope in {**ABB_ARTHEXIS_RELEASE_TRAIN_SCOPES, **ABB_ARTHEXIS_ISSUE_DRIVE_SCOPES, **ABB_ARTHEXIS_OBSERVATION_SCOPES, **ABB_ARTHEXIS_TRAIN_SETUP_SCOPES, **ABB_ARTHEXIS_BROWSER_AUTH_SCOPES}.items():
            route = "ocpp_abb_1_arthexis__" + name
            self.assertEqual(routes[route][3], scope)
            self.assertEqual(abb_drive_allowed("arthexis", name, "read"), scope == "read")
            validate_abb_relay_request({"operation": "provider_owner_" + scope,
                "provider": "arthexis", "tool": name, "arguments": {}})
            if scope == "execute":
                with self.assertRaises(PermissionError):
                    route_provider_call(routes, route, {}, authorized_scope="read", invoke=Mock())
            tool = next(t for t in full["tools"] if t["name"] == name)
            for key in tuple(tool["annotations"]):
                original = tool["annotations"][key]
                tool["annotations"][key] = not original
                self.assertFalse(abb_provider_catalog_allowed(full))
                tool["annotations"][key] = original
        self.assertFalse(abb_provider_catalog_allowed({**full, "tools": full["tools"][1:]}))
        self.assertFalse(abb_provider_catalog_allowed({**full, "tools": full["tools"] + [full["tools"][-1]]}))
        self.assertFalse(abb_drive_allowed("arthexis", "arthexis_drive_release_train_dispatch", "execute"))
        self.assertFalse(abb_drive_allowed("arthexis", "arthexis_drive_issue_delete", "execute"))
        legacy = {**full, "tools": [t for t in full["tools"] if t["name"] in ABB_ARTHEXIS_TRAIN_CATALOG]}
        self.assertTrue(abb_provider_catalog_allowed(legacy))
        previous = {**full, "tools": [t for t in full["tools"] if t["name"] in ABB_ARTHEXIS_OBSERVATION_CATALOG]}
        self.assertEqual(len(previous["tools"]), 33)
        self.assertTrue(abb_provider_catalog_allowed(previous))
        prior = {**full, "tools": [t for t in full["tools"] if t["name"] in ABB_ARTHEXIS_TRAIN_SETUP_CATALOG]}
        self.assertEqual(len(prior["tools"]), 37)
        self.assertTrue(abb_provider_catalog_allowed(prior))

    def test_browser_pairing_only_existing_execute_authority(self):
        import copy
        full = catalog()
        full["tools"] = [
            {"name": name, "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": scope == "read", "destructiveHint": False,
                             "idempotentHint": True, "openWorldHint": False}}
            for name, scope in ABB_ARTHEXIS_CURRENT_SCOPES.items()]
        name = "arthexis_browser_authenticate"
        args = {"challenge_id": "fixture"}
        self.assertTrue(abb_provider_catalog_allowed(full))
        _, routes = catalog_from_nodes((), {NODE: {"node": NODE, "providers": [full]}})
        route = "ocpp_abb_1_arthexis__" + name
        self.assertEqual(routes[route][3], "execute")
        bound, legacy = Mock(return_value={"approved": True}), Mock()
        with self.assertRaises(PermissionError):
            route_provider_call(routes, route, args, authorized_scope="read", invoke=legacy,
                                verified_principal="a"*24, invoke_principal=bound)
        bound.assert_not_called()
        self.assertEqual(route_provider_call(routes, route, args, authorized_scope="execute",
            invoke=legacy, verified_principal="a"*24, invoke_principal=bound), {"approved": True})
        legacy.assert_not_called()
        with self.assertRaises(PermissionError):
            validate_abb_relay_request({"operation": "provider_owner_read", "provider": "arthexis",
                                        "tool": name, "arguments": args})
        validate_abb_relay_request({"operation": "provider_owner_execute", "provider": "arthexis",
                                    "tool": name, "arguments": args})
        self.assertFalse(abb_drive_allowed("arthexis", "arthexis_browser_enroll", "execute"))
        tool = next(t for t in full["tools"] if t["name"] == name)
        for key in tool["annotations"]:
            bad = copy.deepcopy(full)
            next(t for t in bad["tools"] if t["name"] == name)["annotations"].pop(key)
            self.assertFalse(abb_provider_catalog_allowed(bad))

    def test_relay_denies_unlisted_and_legacy(self):
        args = {"provider": "arthexis", "tool": "arthexis_drive_prepare", "arguments": {}}
        for op, provider, tool in (("provider_read", "arthexis", args["tool"]),
                                   ("provider_call", "arthexis", args["tool"]),
                                   ("provider_owner_read", "arthexis", args["tool"]),
                                   ("provider_owner_execute", "ocpp", "charger_list"),
                                   ("provider_owner_execute", "arthexis", "arbitrary")):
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
            assert call.call_args.args == ( (registration(),), )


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
            assert name in staged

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
