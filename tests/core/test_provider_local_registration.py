"""Disposable CSMS read-only publication; never run services or touch /etc."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import provider_local_registration as registration
from gway_remote.cli import provider
from gway_remote.mcp_source_registry import SourceRegistration


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.registry = self.home / "registry"
        self.registry.mkdir()
        self.policy = self.home / "policy.json"
        self.policy.write_text('{"enabled":true,"execute":false}')
        self.root = self.home / ".local/share/ocpp-csms"
        release = self.root / "releases" / ("a" * 12)
        bin_path = release / "venv/bin"
        bin_path.mkdir(parents=True)
        artifact = bin_path / "ocpp-csms-mcp"
        artifact.write_bytes(b"inert CSMS fixture")
        artifact.chmod(0o755)
        (self.root / "current").symlink_to(release)
        stable = self.root / "current/venv/bin/ocpp-csms-mcp"
        data = self.home / "ocpp-csms-data/schemas/1"
        data.mkdir(parents=True)
        self.active = (self.home, 42, ("python", str(bin_path / "ocpp-csms"),
                                      "--data-dir", str(data), "serve"))
        self.manifest = {"schema_version": 1, "source_id": "ocpp", "revision": "a" * 40,
                         "transport": {"type": "stdio", "executable": str(stable),
                                       "argv": [str(stable), "--data-dir", str(data)],
                                       "executable_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()},
                         "tools": [{"name": name, "description": "Read recorded observations",
                                    "inputSchema": {"type": "object"},
                                    "annotations": {"readOnlyHint": True}}
                                   for name in sorted(registration._TOOLS)]}
        def local_read(path):
            return json.loads(path.read_text())
        for key, replacement in [
            ("INSTALL_DIR", str(self.registry)), ("_POLICY", self.policy),
            ("_read_admin_json", local_read), ("_trusted_directory", lambda _: None),
            ("_active_service", lambda: self.active), ("_csms_home", lambda: self.home),
        ]:
            mock = patch.object(registration, key, replacement)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(registration.os, "geteuid", return_value=0)
        mock.start()
        self.addCleanup(mock.stop)

    def register(self, preview=False):
        return registration.register_local(json.dumps(self.manifest).encode(), no_mutate=preview)

    def test_plan_publish_and_idempotent_same_binding(self):
        plan = self.register(preview=True)
        self.assertFalse(plan["registered"])
        self.assertFalse(plan["changed"])
        self.assertEqual(list(self.registry.iterdir()), [])
        result = self.register()
        dest = self.registry / "ocpp.json"
        original = dest.stat()
        self.assertTrue(result["registered"] and result["changed"])
        self.assertEqual(result["runtime_catalog_verification"], "not_checked")
        self.assertEqual(set(json.loads(dest.read_text())), {"source_id", "revision", "executable", "argv"})
        self.assertFalse(self.register()["changed"])
        self.assertEqual(original.st_ino, dest.stat().st_ino)
        self.assertEqual(original.st_mtime_ns, dest.stat().st_mtime_ns)
        self.assertNotIn(str(self.home), json.dumps(result))

    def test_never_overwrite_existing_different_binding(self):
        dest = self.registry / "ocpp.json"
        dest.write_text('{"source_id":"ocpp","revision":"different"}')
        before = dest.read_bytes()
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(before, dest.read_bytes())

    def test_reject_disabled_or_execute_policy(self):
        for policy in [{"enabled": False, "execute": False}, {"enabled": True, "execute": True},
                       {"enabled": 1, "execute": 0}]:
            self.policy.write_text(json.dumps(policy))
            with self.assertRaises(ValueError):
                self.register()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_reject_additional_arguments_or_other_source(self):
        self.manifest["transport"]["argv"].append("--enable-execute")
        with self.assertRaises(ValueError):
            self.register()
        self.manifest["transport"]["argv"].pop()
        self.manifest["source_id"] = "other"
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_reject_changed_active_writer_or_artifact(self):
        self.active = (*self.active[:2], ("python", "/other", "serve"))
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_reject_non_read_tool(self):
        self.manifest["tools"][0]["annotations"]["readOnlyHint"] = False
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_reject_policy_change_before_publication(self):
        with patch.object(registration, "_read_policy", side_effect=[True, False]):
            with self.assertRaises(ValueError):
                self.register()
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_refuse_source_changes_and_preserve_legacy_deployment(self):
        dest = self.registry / "ocpp.json"
        self.register()
        manifest = json.loads(dest.read_text())
        manifest["deployment"] = {"fixture": "keep"}
        dest.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(json.loads(dest.read_text()), manifest)

    def test_non_admin_refused(self):
        with patch.object(registration.os, "geteuid", return_value=1000):
            with self.assertRaises(ValueError):
                self.register()
        self.assertEqual(list(self.registry.iterdir()), [])


    def test_withdraw_exact_registration_even_if_stopped(self):
        self.register()
        dest = self.registry / "ocpp.json"
        self.policy.write_text('{"enabled": false, "execute": false}')
        self.active = None
        plan = registration.unregister_local("ocpp", "a" * 40, no_mutate=True)
        self.assertTrue(plan["registered"])
        self.assertFalse(plan["changed"])
        self.assertTrue(dest.exists())
        result = registration.unregister_local("ocpp", "a" * 40)
        self.assertTrue(result["changed"])
        self.assertFalse(result["registered"])
        self.assertFalse(dest.exists())
        self.assertFalse(registration.unregister_local("ocpp", "a" * 40)["changed"])

    def test_withdraw_refuses_other_revision_or_source(self):
        self.register()
        dest = self.registry / "ocpp.json"
        before = dest.read_bytes()
        for source, revision in [("ocpp", "b" * 40), ("other", "a" * 40)]:
            with self.assertRaises(ValueError):
                registration.unregister_local(source, revision)
        self.assertEqual(dest.read_bytes(), before)

    def test_withdraw_refuses_execute_or_deployment_manifest(self):
        self.register()
        dest = self.registry / "ocpp.json"
        original = json.loads(dest.read_text())
        for mutate in ({"argv": original["argv"] + ["--enable-execute"]},
                       {"deployment": {"legacy": True}}):
            content = {**original, **mutate}
            dest.write_text(json.dumps(content))
            with self.assertRaises(ValueError):
                registration.unregister_local("ocpp", "a" * 40)
            self.assertEqual(json.loads(dest.read_text()), content)

    def test_list_is_sanitized_and_stable(self):
        self.register()
        dest = self.registry / "ocpp.json"
        data = json.loads(dest.read_text())
        entry = SourceRegistration(data["source_id"], data["revision"],
                                   data["executable"], tuple(data["argv"]), "arthe", True)
        with patch.object(registration, "discover_installed_providers", return_value=(entry,)):
            result = registration.list_registered()
        self.assertEqual(result["count"], 1)
        self.assertFalse(result["changed"])
        self.assertEqual(result["providers"], [{"source_id": "ocpp", "revision": "a" * 40,
                                               "registered": True, "enabled": True}])
        self.assertNotIn(str(self.home), json.dumps(result))
        with patch.object(registration, "discover_installed_providers", side_effect=[(entry,), ()]):
            with self.assertRaises(ValueError):
                registration.list_registered()

    def test_cli_list_and_withdraw_named_flags(self):
        self.register()
        parser = argparse.ArgumentParser()
        provider.register(parser.add_subparsers(dest="command"), [])
        output = io.StringIO()
        timing = io.StringIO()
        with patch.object(registration, "discover_installed_providers", return_value=()):
            args = parser.parse_args(["provider", "list", "-j", "-M", "-t"])
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(timing):
                self.assertTrue(provider.dispatch(args, parser))
        self.assertEqual(json.loads(output.getvalue())["count"], 0)
        self.assertIn("provider list:", timing.getvalue())
        output = io.StringIO()
        args = parser.parse_args(["provider", "unregister", "--source-id", "ocpp",
                                  "--revision", "a" * 40, "-M", "-j"])
        with contextlib.redirect_stdout(output):
            self.assertTrue(provider.dispatch(args, parser))
        self.assertEqual(json.loads(output.getvalue())["status"], "withdrawal_planned")
        self.assertTrue((self.registry / "ocpp.json").exists())


class EmptyRegistryWithdrawalTests(unittest.TestCase):
    def test_first_install_missing_registry_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "not-created"
            with patch.object(registration, "INSTALL_DIR", str(registry)), \
                 patch.object(registration.os, "geteuid", return_value=0):
                for no_mutate in (True, False):
                    result = registration.unregister_local("ocpp", "a" * 40, no_mutate=no_mutate)
                    self.assertFalse(result["registered"])
                    self.assertFalse(result["changed"])
                    self.assertFalse(registry.exists())

    def test_existing_symlink_is_not_an_absent_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "not-trusted"
            registry.symlink_to(Path(directory) / "missing")
            with patch.object(registration, "INSTALL_DIR", str(registry)), \
                 patch.object(registration.os, "geteuid", return_value=0):
                with self.assertRaises(ValueError):
                    registration.unregister_local("ocpp", "a" * 40)
            self.assertTrue(registry.is_symlink())
