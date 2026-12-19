"""Contracts for narrow, rollback-managed Android OAuth activation."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class AndroidOAuthActivationTests(unittest.TestCase):
    def test_exclusively_managed_existing_gateway(self):
        plan = (ROOT / "ansible/playbooks/watchtower-android-oauth.yml").read_text()
        self.assertIn("Refuse an existing unmanaged external association", plan)
        self.assertIn("Reject conflicting Nginx route before reloading", plan)
        self.assertIn("nginx-android-oauth.conf.disabled", plan)
        self.assertIn("GWAY_MCP_ANDROID_OAUTH_ENABLED=1", plan)
        self.assertNotIn("GWAY_MCP_ABB_CSMS_READ_ENABLED", plan)
        self.assertNotIn("get_login_creds", plan)
        self.assertNotIn("link.env", plan)
        self.assertNotIn("credentials.sqlite", plan)
        self.assertNotIn("gway-mcp-gateway.service", plan)
        self.assertIn("when: not paths.results[3].stat.exists", plan)
        self.assertIn("Verify legacy OAuth metadata and PKCE still respond", plan)

    def test_activation_after_reviewed_runtime_and_rolls_back(self):
        wrapper = (ROOT / "scripts/watchtower-auto-deploy.sh").read_text()
        self.assertLess(wrapper.index('watchtower_mcp_transaction "$tmp/source" "$sha"'), wrapper.index("/watchtower-android-oauth.yml"))
        plan = (ROOT / "ansible/playbooks/watchtower-android-oauth.yml").read_text()
        prepare, rollback = plan.split("      rescue:", 1)
        self.assertIn("Verify exact public certificate association", prepare)
        self.assertIn("Verify callback is only a no-store fallback", prepare)
        self.assertIn("Restore exact existing proxy snippet", rollback)
        self.assertIn("when: not item.stat.exists", rollback)
        self.assertIn("Validate restored Nginx config before reload", rollback)

    def test_reload_convergence_is_bounded_and_html_is_not_parsed(self):
        plan = (ROOT / "ansible/playbooks/watchtower-android-oauth.yml").read_text()
        self.assertIn("until: live_asset.status | default(0) == 200", plan)
        self.assertIn("live_asset.json | default([])", plan)
        self.assertNotIn("live_asset.content | from_json", plan)
        self.assertIn("retries: 5", plan)
        self.assertIn("origin_asset_status", plan)
        self.assertNotIn("--insecure", plan)
