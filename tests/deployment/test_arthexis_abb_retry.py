"""Hermetic tests for owner-authorized recovery of a terminal ABB deployment."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
BASE = hashlib.sha256(("arthexis-main-v1:" + SHA).encode()).hexdigest()[:32]
spec = importlib.util.spec_from_file_location("retry_stage", ROOT / "scripts/stage-abb-deployments.py")
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
shell = (ROOT / "scripts/reconcile-arthexis-main.sh").read_text()
selection = shell.split("def child(target, parent):", 1)[1].split("print(*select(", 1)[0]
namespace = {"hashlib": hashlib}
exec("def child(target, parent):" + selection, namespace)
select = namespace["select"]
child = namespace["child"]


def receipt(rid=BASE, **overrides):
    return {"application": "arthexis", "request_id": rid, "revision": SHA,
            "state": "failed", "cleanup_verified": True, "exit_code": 2,
            "finished_at": "2026-12-15T02:27:55Z", **overrides}


class RetryTests(unittest.TestCase):
    def test_syntax_and_owner_only_dispatch(self):
        subprocess.run(["bash", "-n", str(ROOT / "scripts/reconcile-arthexis-main.sh")], check=True)
        workflow = (ROOT / ".github/workflows/arthexis-abb-auto.yml").read_text()
        self.assertIn("retry_failed_request:", workflow)
        self.assertIn('"$GITHUB_EVENT_NAME" == workflow_dispatch && "$GITHUB_ACTOR" == arthexis', workflow)

    def test_scheduled_run_never_creates_retry(self):
        self.assertEqual(select({}, SHA, ""), (BASE, 1))
        self.assertEqual(select({BASE: receipt()}, SHA, ""), (BASE, 0))

    def test_explicit_retry_is_deterministic_and_reconciles_existing_child(self):
        rid = child(SHA, BASE)
        rows = {BASE: receipt()}
        self.assertEqual(select(rows, SHA, BASE), (rid, 1))
        rows[rid] = receipt(rid)
        self.assertEqual(select(rows, SHA, BASE), (rid, 0))
        self.assertEqual(select(rows, SHA, ""), (rid, 0))
        self.assertEqual(select(rows, SHA, rid), (child(SHA, rid), 1))
        rows[rid]["state"] = "running"
        self.assertEqual(select(rows, SHA, BASE), (rid, 0))
        rows[rid]["state"] = "uncertain"
        with self.assertRaises(RuntimeError):
            select(rows, SHA, BASE)

    def test_rejects_unsafe_or_unrelated_retry(self):
        for change in ({"cleanup_verified": False}, {"state": "uncertain"},
                       {"state": "succeeded"}, {"state": "running"},
                       {"revision": "b" * 40}, {"application": "ocpp_reports"},
                       {"exit_code": 0}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                select({BASE: receipt() | change}, SHA, BASE)
        with self.assertRaises(RuntimeError):
            select({}, SHA, BASE)
        with self.assertRaises(RuntimeError):
            select({BASE: receipt(), "f"*32: receipt("f"*32)}, SHA, BASE)
        with self.assertRaises(RuntimeError):
            select({BASE: receipt(), "f"*32: receipt("f"*32) | {
                "revision": "b"*40, "state": "running"}}, SHA, BASE)

    def test_failed_receipt_validation_preserves_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage, "RECEIPTS", Path(tmp)):
            path = Path(tmp) / ("request-" + BASE + ".json")
            raw = json.dumps(receipt()).encode()
            path.write_bytes(raw)
            path.chmod(0o600)
            self.assertEqual(stage.read_failed_receipt(BASE, SHA, os.getuid()), receipt())
            self.assertEqual(path.read_bytes(), raw)
            for change in ({"cleanup_verified": False}, {"revision": "b"*40}, {"state": "uncertain"}):
                path.write_text(json.dumps(receipt() | change))
                with self.assertRaises(PermissionError):
                    stage.read_failed_receipt(BASE, SHA, os.getuid())
            path.write_bytes(raw)
            path.chmod(0o644)
            with self.assertRaises(PermissionError):
                stage.read_failed_receipt(BASE, SHA, os.getuid())

    def test_recipe_replacement_archives_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            playbook = root / "arthexis.yml"
            archive = root / (".failed-" + BASE + ".arthexis.yml")
            playbook.write_bytes(b"original")
            def fixture_read(path, mode=None):
                self.assertFalse(path.is_symlink())
                return path.read_bytes()
            with patch.object(stage, "read_root_file", side_effect=fixture_read):
                stage.replace_failed_playbook(root, b"corrected", BASE)
                stage.replace_failed_playbook(root, b"corrected", BASE)
                self.assertEqual(archive.read_bytes(), b"original")
                self.assertEqual(playbook.read_bytes(), b"corrected")
                with self.assertRaises(RuntimeError):
                    stage.replace_failed_playbook(root, b"different", BASE)
                self.assertEqual(archive.read_bytes(), b"original")

    def test_private_config_accepts_only_expected_webhook_settings(self):
        recipe = (ROOT / "deploy/abb/arthexis.yml").read_text()
        task = recipe.split("Validate persistent owner-controlled web and mail configuration", 1)[1]
        validator = textwrap.dedent(task.split("          - |\n", 1)[1].split("      no_log:", 1)[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "site.env"
            code = validator.replace('"/etc/arthexis"', repr(tmp)).replace(
                "s.st_uid == 0", "s.st_uid == " + str(os.getuid()))
            good = ("ARTHEXIS_PUBLIC_WEB=1\nARTHEXIS_GITHUB_WEBHOOK_SECRET=" + "a"*64 +
                    "\nARTHEXIS_GITHUB_WEBHOOK_KEY_DIR=/var/lib/arthexis/webhook-keys\n"
                    "ARTHEXIS_GITHUB_WEBHOOK_LEGACY_SCOPE=1352560928:1:arthexis/example\n")
            path.write_text(good)
            path.chmod(0o600)
            def validate():
                return subprocess.run([sys.executable, "-c", code], capture_output=True).returncode
            self.assertEqual(validate(), 0)
            self.assertEqual(path.read_text(), good)
            for bad in ("UNRECOGNIZED=1\n", "ARTHEXIS_PUBLIC_WEB=0\n"):
                path.write_text(good + bad)
                self.assertNotEqual(validate(), 0)
            for bad in (good.replace("/var/lib/arthexis/webhook-keys", "/tmp/keys"),
                        good.replace("1352560928:1:arthexis/example", "invalid"),
                        good.replace("a"*64, "short")):
                path.write_text(bad)
                self.assertNotEqual(validate(), 0)
            path.write_text(good)
            path.chmod(0o644)
            self.assertNotEqual(validate(), 0)
