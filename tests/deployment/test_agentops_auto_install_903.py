from unittest.mock import Mock

import pytest

from gway_remote import agentops_auto_install as auto
from gway_remote.attempts import mark, read_attempts
from gway_remote.best_effort import appliance_lock
from tests.deployment.test_agentops_auto_admission_903 import SHA, NEW, github, workflow


@pytest.fixture
def installer(monkeypatch):
    policy = Mock()
    monkeypatch.setattr(auto, "require_local_deployment", policy)
    launch = Mock(side_effect=lambda sha, *, before_install: before_install())
    monkeypatch.setattr("gway_remote.__main__.deploy_agent_ops", launch)
    return launch, policy


def test_canonical_installer_runs_once_and_records_before_invocation(tmp_path, installer):
    launch, policy = installer

    def accept(sha, install):
        assert read_attempts(tmp_path)["gway-agent-ops"]["status"] == "started"
        with pytest.raises(RuntimeError, match="already active"):
            with appliance_lock(tmp_path / "appliance.lock"):
                pass
        install()
        return sha

    result = auto.execute(github([workflow()], heads=(SHA, SHA, SHA)),
                          SHA, accept=accept, directory=tmp_path)
    assert result["status"] == "installed"
    assert result["ci_run_id"] == 7
    assert launch.call_count == 1
    policy.assert_called_once_with("gway-agent-ops")
    assert read_attempts(tmp_path)["gway-agent-ops"]["status"] == "installed"


@pytest.mark.parametrize("status", ["started", "installed", "failed"])
def test_dedup_uses_existing_manual_appliance_ledger(status, tmp_path, installer):
    mark("gway-agent-ops", SHA, status, tmp_path)
    client = Mock()
    assert auto.execute(client, SHA, accept=Mock(), directory=tmp_path)["decision"] == "idle"
    client.get.assert_not_called()
    installer[0].assert_not_called()


def test_blocked_ci_and_concurrent_install_never_reserve_attempt(tmp_path, installer):
    result = auto.execute(github([workflow(conclusion="failure")]), SHA,
                          accept=Mock(), directory=tmp_path)
    assert result["decision"] == "blocked"
    assert read_attempts(tmp_path) == {}
    with appliance_lock(tmp_path / "appliance.lock"):
        with pytest.raises(RuntimeError, match="already active"):
            auto.execute(Mock(), SHA, accept=Mock(), directory=tmp_path)
    installer[0].assert_not_called()


def test_supersession_before_launch_does_not_install_or_replay(tmp_path, installer):
    filesystem = Mock()

    def launch(sha, *, before_install):
        before_install()
        filesystem(sha)

    installer[0].side_effect = launch
    with pytest.raises(RuntimeError, match="main changed"):
        auto.execute(github([workflow()], heads=(SHA, SHA, NEW)), SHA,
                     accept=lambda _, install: install(), directory=tmp_path)
    filesystem.assert_not_called()
    assert read_attempts(tmp_path)["gway-agent-ops"]["status"] == "failed"


def test_health_mismatch_or_no_install_cannot_mark_success(tmp_path, installer):
    def bad_health(sha, install):
        install()
        return NEW

    with pytest.raises(RuntimeError, match="active revision not verified"):
        auto.execute(github([workflow()], heads=(SHA, SHA, SHA)),
                     SHA, accept=bad_health, directory=tmp_path / "wrong")
    with pytest.raises(RuntimeError, match="active revision not verified"):
        auto.execute(github([workflow()]), SHA,
                     accept=lambda sha, install: sha, directory=tmp_path / "not-run")
    for case in ("wrong", "not-run"):
        assert read_attempts(tmp_path / case)["gway-agent-ops"]["status"] == "failed"
