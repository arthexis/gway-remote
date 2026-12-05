"""Offline guards for the bounded owner-operated benchmark."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]


class WatchtowerRoutingWindowTests(unittest.TestCase):
    def test_exact_owner_manual_trigger_and_cleanup(self):
        workflow = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        shell = ROOT / "scripts/watchtower-routing-window.sh"
        subprocess.run(["sh", "-n", shell], check=True)
        content = shell.read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertIn("if: always()", workflow)
        self.assertIn("StrictHostKeyChecking=yes", workflow)
        self.assertIn("readlink /opt/gway-mcp/current", content)
        self.assertLess(content.index("--on-active=180s"),
                        content.index("tee \"$dropin\""))
        self.assertIn('grep -Fxq "$marker"', content)
        self.assertIn('systemctl restart "$unit"', content)

    def test_ssh_compare_uses_fixed_paired_reads_without_restarting(self):
        shell = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        mode = shell.split('if [ "$mode" = ssh_compare ]; then', 1)[1].split('if [ "$mode" = start ]; then', 1)[0]
        probe = mode.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        compile(probe, "read-only benchmark", "exec")
        self.assertIn('"operation": "provider_read"', probe)
        self.assertIn('for i in range(4)', probe)
        self.assertIn('"-O", "check"', probe)
        self.assertNotIn("systemctl restart", mode)
        self.assertNotIn("RequestLedger", probe)

    def test_report_prints_only_aggregates(self):
        script = (ROOT / "scripts/watchtower-routing-window.sh").read_text()
        parser = script.split("python3 -c '\n")[-1].rsplit("\n'\n", 1)[0]
        prefix = "gway_mcp_directed_timing "
        fixture = ["ignore sensitive line", prefix + json.dumps({
            "discovery_ms": 2, "forwarding_ms": 12, "outcome": "forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 4, "forwarding_ms": 8, "outcome": "forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 5, "forwarding_ms": None, "outcome": "not_forwarded",
        }), prefix + json.dumps({
            "discovery_ms": 5, "forwarding_ms": 8, "outcome": "forwarded", "extra": "do not emit",
        })]
        out = subprocess.run([sys.executable, "-c", parser], input="\n".join(fixture),
                             text=True, capture_output=True, check=True).stdout
        self.assertNotIn("sensitive", out)
        self.assertNotIn("extra", out)
        self.assertEqual(json.loads(out.split("=", 1)[1]), {
            "discovery_ms": {"median": 3, "max": 4},
            "forwarding_ms": {"median": 10, "max": 12},
            "forwarded": 2, "incomplete": 1,
        })
