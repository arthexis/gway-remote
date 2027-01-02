"""Run the aggregate callback in a local play with a fake journal transport."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class WatchtowerEventTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ansible-playbook"), "requires Ansible")
    def test_pinned_callback_exports_only_reviewed_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scripts = root / "scripts"
            scripts.mkdir()
            plugins = scripts / "watchtower_callbacks"
            shutil.copytree(ROOT / "scripts/watchtower_callbacks", plugins)
            (root / "ansible").symlink_to(ROOT / "ansible")
            stage = (ROOT / "scripts/stage-mcp-runtime.py").read_text()
            events = root / "events"
            (scripts / "stage-mcp-runtime.py").write_text(stage + f"""
def deployment_event(message, priority=6):
    with open({str(events)!r}, "a") as stream:
        print(message, file=stream)
""")
            attempt, revision = "a" * 32, "b" * 40
            witness = f"gway_mcp_compatible {attempt} {revision}"
            task = "Journal exact releases and guard incompatible transitions"
            play = root / "fixture.yml"
            play.write_text(f"""- hosts: localhost
  gather_facts: false
  tasks:
    - name: Identify the verified forward compatible transaction in the local journal
      debug:
        msg: "{witness}"
    - name: Identify the verified forward compatible transaction in the local journal
      debug:
        msg: "{witness} private fixture"
    - name: {task}
      no_log: true
      fail:
        msg: "private fixture"
""")
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", str(play)],
                env=dict(os.environ, HOME=temp, ANSIBLE_CALLBACK_PLUGINS=str(plugins),
                         GWAY_MCP_TRANSACTION_ATTEMPT=attempt, GWAY_MCP_EVENT_REVISION=revision),
                cwd=root, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(events.read_text().splitlines(), [
                f'    "msg": "{witness}"', f"gway_mcp_task_v1 {attempt} task_failed {task}"])
