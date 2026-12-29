"""Exercise the real local entrypoint and hosted workload admission."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from gway_remote.__main__ import main
from gway_remote.deployment_policy import INVENTORY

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
        argv = ["gway-remote", "run", task, "--repository", repository, "--sha", sha]
        fixture = subprocess.CompletedProcess([], 0, json.dumps({
            "remote_managed_repositories": list(CASES.values()) if allowed is None else allowed
        }), "")
        # Exercise manual_execute itself, including its protected inventory
        # check. Stub external reads and the actual publication boundary.
        with (
            patch("sys.argv", argv),
            patch("socket.gethostname", return_value=node),
            patch("subprocess.run", return_value=fixture) as inventory,
            patch("gway_remote.best_effort.read_attempt") as prior,
            patch("gway_remote.best_effort.main_head", return_value=SHA) as head,
            patch("gway_remote.github_state.ci_for_head", return_value="success") as ci,
            patch("gway_remote.best_effort.component_publication") as publication,
            patch("gway_remote.best_effort._check_publication"),
            patch("gway_remote.best_effort._run_locked_attempt",
                  return_value={"decision": "completed"}) as install,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 1)
                for operation in (prior, head, ci, publication, install):
                    operation.assert_not_called()
                if allowed is None or node != "gway-001":
                    inventory.assert_not_called()
                return None
            inventory.assert_called_once_with(
                ["ansible-inventory", "-i", str(INVENTORY), "--host", "gway-001"],
                check=True, capture_output=True, text=True, timeout=15)
            install.assert_called_once()
            return install.call_args.args[:2]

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
            ("gway-lcd-sound", {"sha": "z" * 40}),
            ("unknown", {}),
            ("arthexis/gway-lcd-sound/", {}),
        ):
            with self.subTest(repo=repo, opts=opts):
                self.assertIsNone(self.cli("lcd-sound-deploy", repo, **opts))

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
