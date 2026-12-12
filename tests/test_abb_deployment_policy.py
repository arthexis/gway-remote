import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta
import json

from gway_remote import abb_deployment_policy as policy
from gway_remote.node_exec_contract import validate_abb_relay_request
from gway_remote.mcp_deployment_resolver import normalize_application, resolve_deployment

SHA = "a" * 40


class AbbDeploymentPolicyTests(unittest.TestCase):
    def test_only_named_deployments(self):
        for operation in ("deployment_preview", "deployment_status", "deployment_run"):
            for application in ("arthexis", "ocpp_reports"):
                validate_abb_relay_request({"operation": operation, "application": application})
            for application in ("ocpp_csms", "agentops", "ocpp-reports", "../arthexis", None, []):
                with self.assertRaises(PermissionError):
                    validate_abb_relay_request({"operation": operation, "application": application})
        validate_abb_relay_request({"operation": "deployment_discovery"})
        self.assertEqual(normalize_application("ocpp-reports"), "ocpp_reports")

    def test_default_denial(self):
        self.assertEqual([r["status"] for r in policy.catalog(read=lambda: {})],
                         ["not_enabled", "not_enabled"])
        with self.assertRaisesRegex(PermissionError, "deployment_not_enabled"):
            policy.resolve("arthexis", read=lambda: {})
        with self.assertRaisesRegex(PermissionError, "deployment_permission_denied"):
            policy.resolve("agentops", read=lambda: {})

    def test_declared_and_unprovisioned_are_distinct(self):
        def declare(app, sha):
            if app == "ocpp_reports":
                raise FileNotFoundError()
            return {"revision": sha}
        rows = policy.catalog(read=lambda: {"arthexis": SHA, "ocpp_reports": SHA}, declare=declare)
        self.assertEqual(rows, [
            {"application": "arthexis", "alias": None, "revision": SHA, "status": "declared"},
            {"application": "ocpp_reports", "alias": "ocpp-reports", "revision": None,
             "status": "declaration_invalid"},
        ])
        with self.assertRaisesRegex(PermissionError, "deployment_declaration_invalid"):
            policy.resolve("ocpp_reports", read=lambda: {"ocpp_reports": SHA}, declare=declare)

    def test_worker_uses_scoped_registry(self):
        with patch("gway_remote.mcp_deployment_resolver.socket.gethostname", return_value="ocpp-abb-1"):
            with patch("gway_remote.abb_deployment_policy.resolve", return_value={"revision": SHA}) as resolve:
                self.assertEqual(resolve_deployment("arthexis"), {"revision": SHA})
                resolve.assert_called_once_with("arthexis")

    def test_duplicate_policy_key(self):
        with self.assertRaises(ValueError):
            policy._unique([("arthexis", SHA), ("arthexis", SHA)])

    def test_root_paths_are_revision_specific(self):
        with patch.object(policy, "_root_owned") as root_owned:
            root_owned.return_value.st_mode = 0o755
            result = policy._declaration("ocpp_reports", SHA)
            self.assertEqual(result["runner"], "/opt/gway-abb-deploy/ocpp-reports/" + SHA + "/deploy.sh")
            self.assertEqual(result["revision"], SHA)
            self.assertTrue(root_owned.called)

    def test_untrusted_runner_rejected(self):
        with patch.object(policy, "_root_owned") as root_owned:
            root_owned.return_value.st_mode = 0o644
            with self.assertRaisesRegex(PermissionError, "deployment_declaration_invalid"):
                policy._declaration("arthexis", SHA)

    def test_receiver_requires_trusted_relay_and_uses_only_local_catalog(self):
        from gway_remote.node_exec_protocol import serve_one
        request = json.dumps({"node": "ocpp-abb-1", "operation": "deployment_discovery",
                              "request_id": "b" * 32}).encode()
        rows = policy.catalog(read=lambda: {})
        with patch("gway_remote.node_exec_protocol.require_account"), patch(
                "gway_remote.abb_deployment_policy.catalog", return_value=rows) as catalog:
            with self.assertRaisesRegex(PermissionError, "trusted relay"):
                serve_one(request, hostname="ocpp-abb-1")
            catalog.assert_not_called()
            result = serve_one(request, hostname="ocpp-abb-1", trusted_relay=True)
            self.assertEqual(result["result"], rows)
            catalog.assert_called_once_with()

    def test_ledger_accepts_only_two_apps_and_binds_request_id(self):
        from gway_remote.watchtower_exec_transport import RequestLedger
        with TemporaryDirectory() as directory:
            ledger = RequestLedger(Path(directory) / "requests.sqlite3")
            args = dict(node="ocpp-abb-1", revision=SHA, principal="test",
                        host_key_sha256="c" * 64,
                        expires_at=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
            for application, request_id in (("arthexis", "a" * 32), ("ocpp_reports", "b" * 32)):
                result = ledger.reserve_deployment(application=application, request_id=request_id, **args)
                self.assertEqual(result["node"], "ocpp-abb-1")
                self.assertEqual(result["state"], "reserved")
                self.assertEqual(ledger.reserve_deployment(application=application, request_id=request_id, **args), result)
            with self.assertRaises(ValueError):
                ledger.reserve_deployment(application="ocpp_reports", request_id="a" * 32, **args)
            with self.assertRaisesRegex(PermissionError, "deployment_permission_denied"):
                ledger.reserve_deployment(application="ocpp_csms", request_id="c" * 32, **args)
