"""Deterministic timing boundaries for AgentOps release rollout."""
import pytest
from gway_remote.deployment_timing import DeploymentTiming


def test_total_and_critical_are_distinct():
    timer = DeploymentTiming(started_monotonic=10.0, started_at="start")
    timer.begin_critical(now=18.0, at="turnover")
    timer.confirm_recovered(healthy=True, now=19.25, at="healthy")
    timer.finish(now=30.0, at="done")
    receipt = timer.receipt()
    assert receipt["total_seconds"] == 20.0
    assert receipt["critical_seconds"] == 1.25
    assert receipt["critical_started_at"] == "turnover"
    assert receipt["critical_finished_at"] == "healthy"
    assert receipt["critical_status"] == "recovered"


def test_failed_health_never_fabricates_recovery_duration():
    timer = DeploymentTiming(started_monotonic=1.0)
    timer.begin_critical(now=2.0)
    with pytest.raises(ValueError):
        timer.confirm_recovered(healthy=False, now=5.0)
    timer.finish(now=9.0)
    assert timer.receipt()["total_seconds"] == 8.0
    assert timer.receipt()["critical_seconds"] is None
    assert timer.receipt()["critical_status"] == "unknown"


def test_no_session_turnover_means_unknown_critical():
    timer = DeploymentTiming(started_monotonic=3.0)
    timer.finish(now=4.0)
    assert timer.receipt()["critical_seconds"] is None
    with pytest.raises(ValueError):
        timer.confirm_recovered(healthy=True, now=5.0)


def test_duplicate_or_backwards_boundaries_fail_closed():
    timer = DeploymentTiming(started_monotonic=10.0)
    timer.begin_critical(now=12.0)
    with pytest.raises(ValueError):
        timer.begin_critical(now=13.0)
    with pytest.raises(ValueError):
        timer.confirm_recovered(healthy=True, now=11.0)
    timer.confirm_recovered(healthy=True, now=14.0)
    with pytest.raises(ValueError):
        timer.confirm_recovered(healthy=True, now=15.0)
    with pytest.raises(ValueError):
        timer.finish(now=9.0)
