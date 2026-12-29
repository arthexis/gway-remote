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
            self.assertEqual(apps, {"ocpp", "ocpp_reports", "gway_remote", "gway_remote_rust"})
            for app in apps:
                self.assertEqual(broker.preview(app)["revision"], pin["revision"])
            with self.assertRaises(PermissionError):
                broker.preview("gway_box")
            host.gethostname.return_value = "gway-002"
            self.assertEqual(resolver.deployment_catalog(), [])

    def test_legacy_route_unchanged(self):
        from gway_remote.manual_deploy_policy import quality_repository, validate_deployment

        for app in ("ocpp", "ocpp_reports", "gway_remote", "gway_remote_rust"):
            repo = quality_repository(app, "gway-004")
            with self.assertRaises(PermissionError):
                validate_deployment(repo, "gway-004")
            with self.assertRaises(PermissionError):
                quality_repository(app, "gway-002")

    def test_runner_digest_and_checkout_binding(self):
        import hashlib
        import json
        import tempfile
        from gway_remote import quality_deploy as quality

        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            share = Path(folder)
            stack.enter_context(patch.object(quality, "SHARE", share))
            stack.enter_context(patch.object(quality, "trusted"))
            stack.enter_context(patch.object(quality, "socket")).gethostname.return_value = "gway-004"
            revision = "a" * 40
            root = share / "ocpp-csms" / "checkouts" / revision
            root.mkdir(parents=True)
            runner = root / "quality-deploy"
            runner.write_bytes(b"fixture")
            runner.chmod(0o755)
            record = share / "ocpp.deployment"
            pin = {"schema": 1, "checkout": str(root), "revision": revision, "runner": str(runner)}
            record.write_text(json.dumps({"deployment": pin,
                                          "sha256": hashlib.sha256(b"fixture").hexdigest()}))
            self.assertEqual(quality.read_pin("ocpp", record), pin)
            with self.assertRaises(ValueError):
                quality.read_pin("ocpp_reports", record)
            runner.write_bytes(b"modified")
            with self.assertRaises(ValueError):
                quality.read_pin("ocpp", record)

    def test_rust_declaration_uses_its_own_reviewed_checkout(self):
        import hashlib
        import json
        import tempfile
        from gway_remote import quality_deploy as quality

        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            share = Path(folder)
            stack.enter_context(patch.object(quality, "SHARE", share))
            stack.enter_context(patch.object(quality, "trusted"))
            stack.enter_context(patch.object(quality, "socket")).gethostname.return_value = "gway-004"
            revision = "a" * 40
            root = share / "gway-remote-rust" / "checkouts" / revision
            root.mkdir(parents=True)
            runner = root / "quality-deploy"
            runner.write_bytes(b"fixture")
            runner.chmod(0o755)
            record = share / "gway_remote_rust.deployment"
            with self.assertRaises(ValueError):
                quality.read_pin("gway_remote_rust", record)
            pin = {"schema": 1, "checkout": str(root), "revision": revision, "runner": str(runner)}
            record.write_text(json.dumps({"deployment": pin,
                                          "sha256": hashlib.sha256(b"fixture").hexdigest()}))
            self.assertEqual(quality.read_pin("gway_remote_rust", record), pin)
            with self.assertRaises(ValueError):
                quality.read_pin("gway_remote", record)

    def test_registry_owner_must_be_root(self):
        from gway_remote.quality_deploy import trusted

        path = SimpleNamespace(is_symlink=lambda: False,
                               lstat=lambda: SimpleNamespace(st_uid=1001, st_mode=0o644))
        with self.assertRaises(PermissionError):
            trusted(path, root=True)
