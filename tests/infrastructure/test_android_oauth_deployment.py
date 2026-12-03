"""Offline deployment inputs for the optional Android App Link."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree

from gway_remote.mcp_link import ANDROID_CONNECT, ANDROID_REDIRECT

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/render-passkey-assetlinks.py"
SPEC = importlib.util.spec_from_file_location("android_assetlinks_renderer", SCRIPT)
RENDERER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RENDERER)


class AndroidOAuthDeploymentTests(unittest.TestCase):
    def test_callback_association_never_grants_passkeys(self):
        data, _ = RENDERER.render("ab" * 32, app_links_only=True)
        [statement] = json.loads(data)
        self.assertEqual(statement["relation"], ["delegate_permission/common.handle_all_urls"])
        self.assertEqual(statement["target"], {
            "namespace": "android_app",
            "package_name": "com.arthexis.gwayremote",
            "sha256_cert_fingerprints": [":".join(["AB"] * 32)],
        })
        previous, _ = RENDERER.render("ab" * 32)
        self.assertEqual(json.loads(previous)[0]["relation"],
                         ["delegate_permission/common.get_login_creds"])

    def test_exact_callback_and_opt_in_routes(self):
        paths = ROOT / "deploy/mcp-bearer"
        snippet = (paths / "nginx-android-oauth.conf.disabled").read_text()
        base = (paths / "nginx-link-locations.example").read_text()
        manifest = ElementTree.parse(ROOT / "android/app/src/main/AndroidManifest.xml")
        ns = "{http://schemas.android.com/apk/res/android}"
        callback = [item for item in manifest.iter("data")
                    if item.get(ns + "host") == "remote.arthexis.com"]
        self.assertEqual(len(callback), 1)
        self.assertEqual(callback[0].get(ns + "scheme"), "https")
        self.assertEqual(callback[0].get(ns + "path"), "/oauth/android/callback")
        self.assertEqual(ANDROID_REDIRECT, "https://remote.arthexis.com/oauth/android/callback")
        locations = (f"location = {ANDROID_CONNECT}", "location = /oauth/android/callback",
                     "location = /.well-known/assetlinks.json")
        for location in locations:
            self.assertIn(location, snippet)
            self.assertNotIn(location, base)
        self.assertEqual(snippet.count("location = "), 3)
        self.assertEqual(snippet.count("access_log off;"), 2)
        self.assertNotIn("19014", snippet)

    def test_cli_writes_only_public_staged_document_and_rejects_broken_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "assetlinks.json"
            cmd = [sys.executable, str(SCRIPT), "--app-links-only",
                   "--signing-cert-sha256", "ab" * 32, "--output", str(output)]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertNotIn("GWAY_WEBAUTHN_ANDROID_ORIGIN", result.stdout)
            self.assertIn("common.handle_all_urls", output.read_text())
            output.unlink()
            broken = Path(directory) / "must-not-be-created"
            output.symlink_to(broken)
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertFalse(broken.exists())
