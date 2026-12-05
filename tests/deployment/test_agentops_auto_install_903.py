from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gway_remote import agentops_auto_install as auto
from gway_remote.attempts import mark, read_attempts
from gway_remote.best_effort import appliance_lock
from tests.deployment.test_agentops_auto_admission_903 import SHA, NEW, github, workflow


class TestAgentOpsAutoInstall(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.policy = self.enterContext(patch.object(auto, "require_local_deployment"))
        self.launch = self.enterContext(patch(
            "gway_remote.__main__.deploy_agent_ops",
            side_effect=lambda sha, *, before_install: before_install(),
        ))

    def test_canonical_installer_runs_once_and_records_before_invocation(self):
        def accept(sha, install):
            assert read_attempts(self.directory)["gway-agent-ops"]["status"] == "started"
            with self.assertRaisesRegex(RuntimeError, "already active"):
                with appliance_lock(self.directory / "appliance.lock"):
                    pass
            install()
            return sha

        result = auto.execute(github([workflow()], heads=(SHA, SHA, SHA)),
                              SHA, accept=accept, directory=self.directory)
        assert result["status"] == "installed"
        assert result["ci_run_id"] == 7
        self.assertEqual(self.launch.call_count, 1)
        self.policy.assert_called_once_with("gway-agent-ops")
        assert read_attempts(self.directory)["gway-agent-ops"]["status"] == "installed"


    def test_dedup_uses_existing_manual_appliance_ledger(self):
        for status in ("started", "installed", "failed"):
            with self.subTest(status=status):
                directory = self.directory / status
                directory.mkdir()
                mark("gway-agent-ops", SHA, status, directory)
                client = Mock()
                self.assertEqual(auto.execute(client, SHA, accept=Mock(), directory=directory)["decision"], "idle")
                client.get.assert_not_called()
                self.launch.assert_not_called()

    def test_blocked_ci_and_concurrent_install_never_reserve_attempt(self):
        result = auto.execute(github([workflow(conclusion="failure")]), SHA,
                              accept=Mock(), directory=self.directory)
        assert result["decision"] == "blocked"
        assert read_attempts(self.directory) == {}
        with appliance_lock(self.directory / "appliance.lock"):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                auto.execute(Mock(), SHA, accept=Mock(), directory=self.directory)
        self.launch.assert_not_called()


    def test_supersession_before_launch_does_not_install_or_replay(self):
        filesystem = Mock()

        def launch(sha, *, before_install):
            before_install()
            filesystem(sha)

        self.launch.side_effect = launch
        with self.assertRaisesRegex(RuntimeError, "main changed"):
            auto.execute(github([workflow()], heads=(SHA, SHA, NEW)), SHA,
                         accept=lambda _, install: install(), directory=self.directory)
        filesystem.assert_not_called()
        assert read_attempts(self.directory)["gway-agent-ops"]["status"] == "failed"


    def test_health_mismatch_or_no_install_cannot_mark_success(self):
        def bad_health(sha, install):
            install()
            return NEW

        with self.assertRaisesRegex(RuntimeError, "active revision not verified"):
            auto.execute(github([workflow()], heads=(SHA, SHA, SHA)),
                         SHA, accept=bad_health, directory=self.directory / "wrong")
        with self.assertRaisesRegex(RuntimeError, "active revision not verified"):
            auto.execute(github([workflow()]), SHA,
                         accept=lambda sha, install: sha, directory=self.directory / "not-run")
        for case in ("wrong", "not-run"):
            assert read_attempts(self.directory / case)["gway-agent-ops"]["status"] == "failed"
