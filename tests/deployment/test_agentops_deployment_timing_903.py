"""Deterministic timing boundaries for AgentOps release rollout."""
import unittest
from gway_remote.deployment_timing import DeploymentTiming


class AgentOpsDeploymentTimingTests(unittest.TestCase):
    def test_total_and_critical_are_distinct(self):
        timer = DeploymentTiming(started_monotonic=10.0, started_at="start")
        timer.begin_critical(now=18.0, at="turnover")
        timer.confirm_recovered(healthy=True, now=19.25, at="healthy")
        timer.finish(now=30.0, at="done")
        receipt = timer.receipt()
        self.assertEqual(receipt["total_seconds"], 20.0)
        self.assertEqual(receipt["critical_seconds"], 1.25)
        self.assertEqual(receipt["critical_started_at"], "turnover")
        self.assertEqual(receipt["critical_finished_at"], "healthy")
        self.assertEqual(receipt["critical_status"], "recovered")

    def test_failed_health_never_fabricates_recovery_duration(self):
        timer = DeploymentTiming(started_monotonic=1.0)
        timer.begin_critical(now=2.0)
        with self.assertRaises(ValueError):
            timer.confirm_recovered(healthy=False, now=5.0)
        timer.finish(now=9.0)
        self.assertEqual(timer.receipt()["total_seconds"], 8.0)
        self.assertIsNone(timer.receipt()["critical_seconds"])

    def test_no_session_turnover_means_unknown_critical(self):
        timer = DeploymentTiming(started_monotonic=3.0)
        timer.finish(now=4.0)
        self.assertIsNone(timer.receipt()["critical_seconds"])
        with self.assertRaises(ValueError):
            timer.confirm_recovered(healthy=True, now=5.0)

    def test_duplicate_or_backwards_boundaries_fail_closed(self):
        timer = DeploymentTiming(started_monotonic=10.0)
        timer.begin_critical(now=12.0)
        with self.assertRaises(ValueError):
            timer.begin_critical(now=13.0)
        with self.assertRaises(ValueError):
            timer.confirm_recovered(healthy=True, now=11.0)
        timer.confirm_recovered(healthy=True, now=14.0)
        with self.assertRaises(ValueError):
            timer.confirm_recovered(healthy=True, now=15.0)
        with self.assertRaises(ValueError):
            timer.finish(now=9.0)

    def test_critical_cannot_start_before_deployment(self):
        timer = DeploymentTiming(started_monotonic=10.0)
        with self.assertRaises(ValueError):
            timer.begin_critical(now=9.0)
        self.assertIsNone(timer.receipt()["critical_started_at"])
        timer.begin_critical(now=10.0, at="valid-start")
        self.assertEqual(timer.receipt()["critical_started_at"], "valid-start")
