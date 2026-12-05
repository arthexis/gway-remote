"""Local, hardware-free operator cutover contract tests."""
import importlib.util
import ssl
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("status_cutover", ROOT / "scripts/agentops-status-https-cutover.py")
cutover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cutover)


class CutoverTests(unittest.TestCase):
    def test_only_manual_owner_trigger(self):
        text = (ROOT / ".github/workflows/agentops-status-https-cutover.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("github.actor == 'arthexis'", text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertNotIn("\n  push:", text)
        self.assertNotIn("\n  schedule:", text)
        self.assertNotIn("secrets.", text)

    def test_certificates_are_individually_trusted_and_purpose_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for role, ip, purpose in (("node", None, "sslclient"),
                                      ("watchtower", "10.18.2.1", "sslserver")):
                with self.subTest(role=role):
                    leaf = cutover.cert(workspace, role, ip)
                    self.assertNotIn(b"PRIVATE KEY", leaf)
                    ssl.PEM_cert_to_DER_cert(leaf.decode())
                    args = ("-verify_ip", ip) if ip else ()
                    bundle = str(workspace / "leaf.pem")
                    cutover.run("/usr/bin/openssl", "verify", "-purpose", purpose, *args,
                                "-CAfile", bundle, bundle)

    def test_addresses_and_input_files_are_narrow(self):
        self.assertEqual(cutover.private("10.1.2.3"), "10.1.2.3")
        for address in ("127.0.0.1", "1.2.3.4", "10.1.2.3/32", "0.0.0.0"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                cutover.private(address)
        with self.assertRaises(ValueError):
            cutover.public_cert(b"-----BEGIN PRIVATE KEY-----")
        with self.assertRaises(ValueError):
            cutover.remote("sh")

    def test_boot_enable_requires_real_recent_https_success(self):
        with (patch.object(cutover.sys, "argv", ["cutover", "verify-enable", cutover.RUNTIME]),
              patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "systemctl") as service,
              patch.object(cutover, "remote", return_value=b"unrelated")):
            with self.assertRaises(RuntimeError):
                cutover.main()
            service.assert_called_once_with("is-active", "--quiet", cutover.WORKER)
