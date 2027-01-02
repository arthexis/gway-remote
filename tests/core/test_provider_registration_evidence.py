"""Disposable installed-binding evidence tests; no live registration."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.cli import provider
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.provider_registration_evidence import verify_installed


class InstalledEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        release = self.root / "releases" / "candidate"
        release.mkdir(parents=True)
        self.artifact = release / "provider"
        self.artifact.write_bytes(b"inert fixture, never executed")
        self.artifact.chmod(0o755)
        (self.root / "current").symlink_to(release, target_is_directory=True)
        stable = str(self.root / "current" / "provider")
        self.registration = SourceRegistration(
            "sample", "a" * 40, str(self.artifact),
            (str(self.artifact), "--read"), "arthe", True)
        self.manifest = {
            "schema_version": 1, "source_id": "sample", "revision": "a" * 40,
            "transport": {"type": "stdio", "executable": stable,
                          "argv": [stable, "--read"],
                          "executable_sha256": hashlib.sha256(self.artifact.read_bytes()).hexdigest()},
            "tools": [{"name": "query", "description": "Read fixture metadata",
                       "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}],
        }
        self.reader = patch("gway_remote.provider_registration_evidence.discover_installed_providers",
                            return_value=(self.registration,))
        self.discovery = self.reader.start()
        self.addCleanup(self.reader.stop)

    def evidence(self):
        return verify_installed(json.dumps(self.manifest).encode())

    def test_exact_binding_verified_without_writes_or_execution(self):
        before = self.artifact.stat()
        result = self.evidence()
        self.assertEqual(result["status"], "installed_binding_verified")
        self.assertTrue(result["registered"])
        self.assertFalse(result["changed"])
        self.assertEqual(result["artifact_verification"], "digest_matched")
        self.assertEqual(result["runtime_catalog_verification"], "not_checked")
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertEqual(before.st_mtime_ns, self.artifact.stat().st_mtime_ns)

    def test_absent_registration_does_not_hash_candidate(self):
        self.discovery.return_value = ()
        with patch("gway_remote.provider_registration_evidence._artifact_digest") as read:
            with self.assertRaises(ValueError):
                self.evidence()
            read.assert_not_called()

    def test_revision_and_argument_mismatch_refused(self):
        self.manifest["revision"] = "b" * 40
        with self.assertRaises(ValueError):
            self.evidence()
        self.manifest["revision"] = "a" * 40
        self.manifest["transport"]["argv"].append("--other")
        with self.assertRaises(ValueError):
            self.evidence()

    def test_changed_digest_or_untrusted_mode_refused(self):
        self.artifact.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.evidence()
        self.manifest["transport"]["executable_sha256"] = hashlib.sha256(b"changed").hexdigest()
        self.artifact.chmod(0o775)
        with self.assertRaises(ValueError):
            self.evidence()

    def test_registry_change_refuses_evidence(self):
        self.discovery.side_effect = [(self.registration,), ()]
        with self.assertRaises(ValueError):
            self.evidence()

    def test_stable_alias_to_other_artifact_refused(self):
        other = self.root / "other"
        other.mkdir()
        (other / "provider").write_bytes(self.artifact.read_bytes())
        (self.root / "current").unlink()
        (self.root / "current").symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.evidence()


    def test_cli_json_timing_and_no_mutate(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        parser = argparse.ArgumentParser()
        provider.register(parser.add_subparsers(dest="command"), [])
        args = parser.parse_args(["provider", "verify-installed", "--manifest",
                                  str(manifest), "-j", "-M", "-t"])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertTrue(provider.dispatch(args, parser))
        self.assertEqual(json.loads(out.getvalue()), self.evidence())
        self.assertIn("provider verify-installed:", err.getvalue())
        self.assertEqual(json.loads(manifest.read_text()), self.manifest)
