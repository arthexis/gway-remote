"""Fence the exact ABB read-only gateway activation."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
PLAY = ROOT / "ansible/playbooks/watchtower-abb-csms-read.yml"


class ABBReadActivationTests(unittest.TestCase):
    def test_read_validation_precedes_enabling_only_one_flag(self):
        src = PLAY.read_text()
        before, after = src.split("    - name: Activate the exact read-only switch", 1)
        self.assertIn("watchtower-routing-probe.py", before)
        self.assertIn("abb_ocpp_catalog_allowed", before)
        self.assertIn("register: abb_preflight", before)
        self.assertIn("when: not abb_paths.results[1].stat.exists", before)
        self.assertIn("'tool': 'charger_list'", before)
        self.assertIn("'operation': 'provider_read'", before)
        self.assertIn("name: Repeat only the pinned read evidence probe", after)
        self.assertNotIn("provider_call", src)
        self.assertNotIn("ocpp-csms.service", src)
        self.assertNotIn("identity_file", src)
        self.assertNotIn("issue-token", src)

    def test_rollback_is_scoped_and_existing_workflow_runs_it(self):
        src = PLAY.read_text()
        after = src.split("      rescue:", 1)[1]
        self.assertIn("Remove only the switch created in this attempt", after)
        self.assertIn("when: not abb_paths.results[1].stat.exists", after)
        self.assertIn("name: Restart only the previously configured MCP gateway", after)
        wrapper = ROOT / "scripts/watchtower-auto-deploy.sh"
        subprocess.run(["sh", "-n", str(wrapper)], check=True)
        self.assertLess(wrapper.read_text().index('watchtower_mcp_transaction "$tmp/source" "$sha"'),
                        wrapper.read_text().index("/watchtower-abb-csms-read.yml"))
