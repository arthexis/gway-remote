"""Exercise the real local entrypoint and hosted workload admission."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from gway_remote.__main__ import run
from gway_remote.cli.local import dispatch

SHA = "a" * 40
CASES = {
    "lcd-sound-deploy": "gway-lcd-sound",
    "ocpp-csms-deploy": "ocpp-csms",
    "ocpp-reports-deploy": "ocpp-reports",
    "agent-ops-deploy": "gway-agent-ops",
    "ap-kiosk-deploy": "gway-ap-kiosk",
    "rfid-deploy": "gway-rfid",
    "bastion-deploy": "gway-bastion",
}
ROOT = Path(__file__).resolve().parents[2]


class RepositoryIdentityTests(unittest.TestCase):
    def cli(self, task, repository, *, sha=SHA, allowed=None, node="gway-001"):
        args = argparse.Namespace(command="run", task=task, repository=repository, sha=sha)
        fixture = subprocess.CompletedProcess([], 0, json.dumps({
            "remote_managed_repositories": list(CASES.values()) if allowed is None else allowed
        }), "")
        with patch("gway_remote.deployment_policy.socket.gethostname", return_value=node), \
             patch("gway_remote.deployment_policy.subprocess.run", return_value=fixture), \
             patch("gway_remote.best_effort.manual_execute", return_value={"decision": "completed"}) as install, \
             patch("gway_remote.github_state.GitHub"), contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            try:
                dispatch(args, argparse.ArgumentParser(), run_task=run)
            except SystemExit as exc:
                self.assertEqual(exc.code, 1)
                install.assert_not_called()
                return None
            return install.call_args.args[1:3] if install.called else ()

    def test_both_exact_names_route_to_same_target(self):
        for task, target in CASES.items():
            for repo in (target, f"arthexis/{target}"):
                with self.subTest(task=task, repo=repo):
                    self.assertEqual(self.cli(task, repo), (target, SHA))

    def test_cannot_bypass_inventory_owner_task_sha_or_node(self):
        for repo, opts in (
            ("evil/gway-lcd-sound", {}),
            ("arthexis/gway-rfid", {}),
            ("gway-rfid", {}),
            ("arthexis/gway-lcd-sound", {"allowed": ["gway-rfid"]}),
            ("gway-lcd-sound", {"allowed": []}),
            ("gway-lcd-sound", {"node": "gway-003"}),
            ("gway-lcd-sound", {"sha": "main"}),
            ("arthexis/gway-lcd-sound/", {}),
        ):
            with self.subTest(repo=repo, opts=opts):
                self.assertIsNone(self.cli("lcd-sound-deploy", repo, **opts))

    def test_system_health_only_accepts_empty_payload(self):
        self.assertEqual(self.cli("system-health", "", sha="", allowed=[]), ())
        self.assertIsNone(self.cli("system-health", "gway-lcd-sound", sha=""))
        self.assertIsNone(self.cli("system-health", "", sha=SHA))

    def test_hosted_payload_names_and_owner_checks(self):
        source = (ROOT / ".github/workflows/remote.yml").read_text()
        body = textwrap.dedent(source.split("run: |\n", 1)[1].split("\n  execute:", 1)[0])
        for task in ("lcd-sound-deploy", "ocpp-csms-deploy"):
            target = CASES[task]
            for repo, expected in ((target, 0), (f"arthexis/{target}", 0),
                                   (f"evil/{target}", 1)):
                with self.subTest(task=task, repo=repo), tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp) / "out"
                    out.touch()
                    result = subprocess.run(["bash", "-c", 'gh() { echo "$SHA"; }\n' + body],
                        env={"TASK": task, "REPO": repo, "SHA": SHA, "PR": "",
                             "GITHUB_OUTPUT": str(out)}, capture_output=True)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertEqual(out.read_text(), f"task={task}\nsha={SHA}\n" if not expected else "")


if __name__ == "__main__":
    unittest.main()
