"""Hermetic checks for the explicit ABB ingress and release-local static tree."""
import hashlib
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch


ABB = Path(__file__).resolve().parents[2] / "deploy/abb"


def collect(source, output):
    css = output / "admin/css/base.css"
    css.parent.mkdir(parents=True)
    css.write_text(source.parent.name)


class IngressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.source = root / "v1/source"
        self.source.mkdir(parents=True)
        self.site = root / "site"
        self.site.write_text("old site")
        self.link = root / "enabled"
        self.link.symlink_to(self.site)
        self.profile = root / "profile"
        self.marker = root / "marker"
        self.reload = Mock()
        self.verify = Mock()
        self.reconcile = runpy.run_path(str(ABB / "arthexis-ingress.py"))["reconcile"]
        ns = self.reconcile.__globals__
        ns.update(ROOT=root, SITE=self.site, PROFILE=self.profile, LINK=self.link,
                  LEGACY_SITE=hashlib.sha256(b'old site').hexdigest(),
                  MARKER=self.marker, reload_site=self.reload, verify=self.verify)
        self.previous = b"# Existing profile\n" + ns["PROFILE_BYTES"]
        self.profile.write_bytes(self.previous)
        for path in (self.profile, self.site):
            path.chmod(0o644)
        self.prepare = runpy.run_path(str(ABB / "arthexis-activate.py"))["prepare_assets"]
        self.prepare.__globals__["collect_assets"] = collect
        self.start_patch = patch.object(runpy, "run_path", return_value={"prepare_assets": self.prepare})
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)

    def test_preview_apply_repeat_and_rollback_pointer(self):
        self.assertTrue(self.reconcile(self.source, False))
        self.assertEqual(self.site.read_text(), "old site")
        self.assertFalse(self.marker.exists())
        self.assertFalse(list(self.source.iterdir()))
        self.assertTrue(self.reconcile(self.source, True))
        self.assertFalse(self.reconcile(self.source, True))
        self.reload.assert_called_once()
        current = self.root / "current"
        second = self.root / "v2/source"
        second.mkdir(parents=True)
        self.prepare(second)
        for src in (self.source, second, self.source):
            pending = self.root / "next"
            pending.symlink_to(src)
            pending.replace(current)
            self.assertEqual((current / ".public-static/admin/css/base.css").read_text(), src.parent.name)

    def test_failed_acceptance_restores_both_inputs(self):
        self.verify.side_effect = RuntimeError("health")
        with self.assertRaisesRegex(RuntimeError, "health"):
            self.reconcile(self.source, True)
        self.assertEqual(self.site.read_text(), "old site")
        self.assertEqual(self.profile.read_bytes(), self.previous)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.reload.call_count, 2)

    def test_refuse_custom_site(self):
        self.site.write_text("owner changes")
        with self.assertRaisesRegex(RuntimeError, "site drift"):
            self.reconcile(self.source, True)
        self.reload.assert_not_called()

    def test_refuse_unrelated_setting(self):
        self.profile.write_bytes(self.previous + b"Environment=OTHER=1\n")
        with self.assertRaises(RuntimeError):
            self.reconcile(self.source, True)
        self.reload.assert_not_called()

    def test_linked_asset_fails_before_config_changes(self):
        def linked(source, output):
            collect(source, output)
            (output / "bad").symlink_to(self.profile)
        self.prepare.__globals__["collect_assets"] = linked
        with self.assertRaises(RuntimeError):
            self.reconcile(self.source, True)
        self.assertFalse((self.source / ".public-static").exists())
        self.reload.assert_not_called()

    def test_site_boundaries(self):
        site = (ABB / "arthexis.com.conf").read_text()
        log = next(line for line in site.splitlines() if line.startswith("log_format"))
        self.assertNotIn("$uri", log)
        self.assertNotIn("$request ", log)
        self.assertNotIn("$args", log)
        self.assertIn("location = /_public-web-ready/ { return 404; }", site)
        self.assertIn("alias /opt/arthexis/current/.public-static/;", site)
        self.assertEqual(site.count("auth_request /_gway_arthexis_web_gate;"), 4)
        self.assertEqual(site.count("client_max_body_size 128k;"), 2)
        self.assertNotIn("python3.12", site)
