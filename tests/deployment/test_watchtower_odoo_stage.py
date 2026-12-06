from pathlib import Path
import unittest


class StagingTests(unittest.TestCase):
    def test_dispatch_has_fixed_owner_and_no_public_or_automatic_trigger(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/watchtower-odoo-stage.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_stage_transfers_only_matching_git_blob(self):
        import base64
        import hashlib
        import runpy
        root = Path(__file__).resolve().parents[2]
        ns = runpy.run_path(str(root / "scripts/watchtower-odoo-stage.py"))
        data = b"reviewed source"
        encoded = base64.b64encode(data).decode()
        self.assertEqual(ns["blob"](encoded, hashlib.sha1(b"blob 15\0" + data).hexdigest()), data)
        with self.assertRaises(ValueError):
            ns["blob"](encoded, "0" * 40)
