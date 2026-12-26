from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gway_remote import agentops_auto_install as auto
from gway_remote.attempts import mark, read_attempts
from gway_remote.best_effort import component_publication
from tests.deployment.test_agentops_auto_admission_903 import SHA, NEW, github, workflow


class TestAgentOpsAutoInstall(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.policy = self.enterContext(patch.object(auto, "require_local_deployment"))
        self.launch = self.enterContext(patch(
            "gway_remote.__main__.deploy_agent_ops",
            side_effect=self._launch,
        ))

    def _launch(self, sha, *, before_install, verify_live):
        self.assertTrue(verify_live)
        self.assertEqual(read_attempts(self.directory)["gway-agent-ops"]["status"], "started")
        with self.assertRaisesRegex(RuntimeError, "already active"):
            with component_publication(self.directory, "gway-agent-ops"):
                pass
        before_install()
        return sha

    def test_canonical_installer_runs_once_and_records_before_invocation(self):
        result = auto.execute(github([workflow()], heads=(SHA, SHA, SHA)),
                              SHA, directory=self.directory)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["ci_run_id"], 7)
        self.assertEqual(self.launch.call_count, 1)
        self.policy.assert_called_once_with("gway-agent-ops")
        self.assertEqual(read_attempts(self.directory)["gway-agent-ops"]["status"], "installed")

    def test_dedup_uses_existing_manual_appliance_ledger(self):
        for status in ("started", "installed", "failed"):
            with self.subTest(status=status):
                directory = self.directory / status
                directory.mkdir()
                mark("gway-agent-ops", SHA, status, directory)
                client = Mock()
                self.assertEqual(auto.execute(client, SHA, directory=directory)["decision"], "idle")
                client.get.assert_not_called()
                self.launch.assert_not_called()

    def test_newer_install_during_ci_retains_its_receipt(self):
        def check(*args, **kwargs):
            with component_publication(self.directory, "gway-agent-ops"):
                mark("gway-agent-ops", NEW, "installed", self.directory)
            return {"status": "ready", "ci_run_id": 7}

        with patch.object(auto, "check", side_effect=check):
            result = auto.execute(Mock(), SHA, directory=self.directory)
        self.assertEqual(result["decision"], "idle")
        self.assertEqual(read_attempts(self.directory)["gway-agent-ops"]["sha"], NEW)
        self.assertEqual(auto.execute(Mock(), NEW, directory=self.directory)["decision"], "idle")
        self.launch.assert_not_called()

    def test_blocked_ci_and_concurrent_install_never_reserve_attempt(self):
        result = auto.execute(github([workflow(conclusion="failure")]), SHA,
                              directory=self.directory)
        assert result["decision"] == "blocked"
        assert read_attempts(self.directory) == {}
        with component_publication(self.directory, "gway-agent-ops"):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                auto.execute(github([workflow()]), SHA, directory=self.directory)
        self.launch.assert_not_called()


    def test_supersession_before_launch_does_not_install_or_replay(self):
        filesystem = Mock()

        def launch(sha, *, before_install, verify_live):
            before_install()
            filesystem(sha)

        self.launch.side_effect = launch
        with self.assertRaisesRegex(RuntimeError, "main changed"):
            auto.execute(github([workflow()], heads=(SHA, SHA, NEW)), SHA,
                         directory=self.directory)
        filesystem.assert_not_called()
        assert read_attempts(self.directory)["gway-agent-ops"]["status"] == "failed"


    def test_health_mismatch_or_missing_evidence_cannot_mark_success(self):
        for proof in (NEW, None):
            with self.subTest(proof=proof):
                self.launch.side_effect = None
                self.launch.return_value = proof
                directory = self.directory / (proof or "missing")
                with self.assertRaisesRegex(RuntimeError, "active revision not verified"):
                    auto.execute(github([workflow()]), SHA, directory=directory)
                self.assertEqual(read_attempts(directory)["gway-agent-ops"]["status"], "failed")


class TestApplianceAgentOpsCIEvent(TestCase):
    def test_inactive_malformed_and_cross_target_events_never_reach_runner(self):
        from textwrap import dedent
        source = (Path(__file__).resolve().parents[2] / ".github/workflows/appliance-deploy.yml").read_text()
        gate = source.split("      - name: Reject unapproved target before deployment jobs", 1)[1]
        code = dedent(gate.split("python3 - <<'PY'\n", 1)[1].split("          PY", 1)[0])
        cases = (
            ("gway-agent-ops", SHA, "0", "refs/heads/main", "arthexis", "gway-001", False),
            ("gway-agent-ops", "x", "1", "refs/heads/main", "arthexis", "gway-001", False),
            ("all", SHA, "1", "refs/heads/main", "arthexis", "gway-001", False),
            ("gway-agent-ops", SHA, "1", "refs/heads/other", "arthexis", "gway-001", False),
            ("gway-agent-ops", SHA, "1", "refs/heads/main", "other-actor", "gway-001", False),
            ("gway-agent-ops", SHA, "1", "refs/heads/main", "arthexis", "gway-002", False),
            ("gway-agent-ops", SHA, "1", "refs/heads/main", "arthexis", "gway-001", True),
            ("all", "", "", "refs/heads/main", "arthexis", "gway-001", True),
        )
        keys = ("REQUESTED_REPOSITORY", "AGENTOPS_CI_SHA", "AUTO_DEPLOY_ENABLED",
                "REQUEST_REF", "REQUEST_ACTOR", "REQUESTED_NODE")
        for *values, allowed in cases:
            with (self.subTest(values=values),
                  patch.dict("os.environ", dict(zip(keys, values))),
                  patch("gway_remote.deployment_policy.require_local_deployment") as local,
                  redirect_stdout(StringIO())):
                if allowed:
                    exec(compile(code, "appliance admission", "exec"), {})
                    local.assert_called_once()
                else:
                    with self.assertRaises(SystemExit):
                        exec(compile(code, "appliance admission", "exec"), {})
                    local.assert_not_called()

    def test_cli_event_never_treats_an_unverified_green_as_success(self):
        for decision, rc in (
            ({"decision": "completed"}, 0),
            ({"decision": "idle"}, 0),
            ({"decision": "blocked", "status": "superseded"}, 0),
            ({"decision": "blocked", "status": "main_ci_not_green"}, 1),
        ):
            with (self.subTest(decision=decision), patch("gway_remote.github_state.GitHub"),
                  patch.object(auto, "execute", return_value=decision) as install,
                  redirect_stdout(StringIO())):
                self.assertEqual(auto.main([SHA]), rc)
                self.assertEqual(install.call_args.args[1], SHA)
