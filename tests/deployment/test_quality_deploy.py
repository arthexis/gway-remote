"""Offline discovery, preview and authorization for quality deployments."""
from contextlib import ExitStack
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class QualityDeploymentTests(unittest.TestCase):
    def test_owner_host_and_arguments(self):
        script = Path(__file__).resolve().parents[2] / "quality-deploy"
        main = runpy.run_path(str(script))["main"]
        with patch.dict(main.__globals__, socket=SimpleNamespace(gethostname=lambda: "gway-002")):
            with self.assertRaises(SystemExit):
                main(["--preview"])
            with self.assertRaises(SystemExit):
                main(["--apply"])

    def test_discovery_and_preview(self):
        from gway_remote import mcp_deployment_broker as broker
        from gway_remote import mcp_deployment_resolver as resolver
        from gway_remote import quality_deploy as quality

        pin = {"schema": 1, "revision": "c" * 40, "checkout": "/owner",
               "runner": "/owner/quality-deploy"}
        with ExitStack() as stack:
            stack.enter_context(patch.object(resolver, "discover_installed_providers", return_value=()))
            host = stack.enter_context(patch.object(quality, "socket"))
            host.gethostname.return_value = "gway-004"
            stack.enter_context(patch.object(quality, "os")).path.lexists.return_value = True
            stack.enter_context(patch.object(quality, "read_pin", return_value=pin))
            apps = {row["application"] for row in resolver.deployment_catalog()}
            self.assertEqual(apps, {"ocpp", "ocpp_reports", "gway_remote"})
            for app in apps:
                self.assertEqual(broker.preview(app)["revision"], pin["revision"])
            with self.assertRaises(PermissionError):
                broker.preview("gway_box")
            host.gethostname.return_value = "gway-002"
            self.assertEqual(resolver.deployment_catalog(), [])

    def test_legacy_route_unchanged(self):
        from gway_remote.manual_deploy_policy import quality_repository, validate_deployment

        for app in ("ocpp", "ocpp_reports", "gway_remote"):
            repo = quality_repository(app, "gway-004")
            with self.assertRaises(PermissionError):
                validate_deployment(repo, "gway-004")
            with self.assertRaises(PermissionError):
                quality_repository(app, "gway-002")
