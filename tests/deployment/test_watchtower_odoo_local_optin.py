from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "scripts" / "watchtower-odoo-local-optin.py"))


class OptInTests(unittest.TestCase):
    def test_identity_rejects_non_odoo_origins_and_unknown_fields(self):
        cfg = {"url": "https://www.gelectriic.com", "database": "fixture", "username": "fixture",
               "password": "fixture-only"}
        self.assertEqual(module["validate_identity"](cfg), cfg)
        for url in ("http://www.gelectriic.com", "https://evil.example", "https://www.gelectriic.com@evil.example"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                module["validate_identity"]({**cfg, "url": url})
        with self.assertRaises(ValueError):
            module["validate_identity"]({**cfg, "scope": "execute"})

    def test_owner_only_voluntary_dispatch(self):
        workflow = (ROOT / ".github/workflows/watchtower-odoo-local-optin.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_probe_only_uses_closed_read_and_logs_only_marker(self):
        code = module["PROBE"]
        compile(code, "Odoo opportunity smoke", "exec")
        self.assertIn("crm_opportunity_search", code)
        self.assertIn('assert reply == {"result":[]}', code)
        self.assertNotIn("create", code)
        self.assertIn('print("odoo_read_probe=passed")', code)

    def test_live_flag_probe_returns_only_grep_status(self):
        from types import SimpleNamespace
        g = module["flag_loaded"].__globals__
        with patch.dict(g, {"run": lambda *args: b"123"}), patch(
                "subprocess.run", return_value=SimpleNamespace(returncode=0)) as invoke:
            self.assertTrue(module["flag_loaded"]())
            self.assertIn("-zFxq", invoke.call_args.args[0])
            self.assertIn("/proc/123/environ", invoke.call_args.args[0])
            self.assertEqual(invoke.call_args.kwargs["capture_output"], True)
