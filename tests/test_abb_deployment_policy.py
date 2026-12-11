import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import os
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
