"""Deterministic acceptance tests for the transport-neutral release transaction."""
import unittest
from unittest.mock import Mock

from gway_remote.agentops_release_transaction import (
    ReleaseActions, ReleaseRecoveryError, deploy_agentops,
)


def actions(events, *, fail_at=None, probe_results=(True,)):
    probes = iter(probe_results)

    def action(name):
        def run():
            events.append(name)
            if name == fail_at:
                raise RuntimeError(name)
        return run

    def probe():
        events.append("probe")
        return next(probes)

    return ReleaseActions(
        stage=action("stage"),
        activate=action("activate"),
        publish=action("publish"),
        renew_agentops=action("renew"),
        probe_agentops=probe,
        restore_previous=action("restore"),
    )


class AgentOpsReleaseTransactionTests(unittest.TestCase):
    def test_success_only_renews_agentops_after_publication(self):
        events = []
        result = deploy_agentops(actions(events))
        self.assertEqual(result["status"], "deployed")
        self.assertEqual(events, ["stage", "activate", "publish", "renew", "probe"])
        self.assertEqual(result["timing"]["critical_status"], "recovered")

    def test_publish_failure_restores_previous_and_probes(self):
        events = []
        with self.assertRaisesRegex(RuntimeError, "previous release restored"):
            deploy_agentops(actions(events, fail_at="publish"))
        self.assertEqual(events, [
            "stage", "activate", "publish", "restore", "renew", "probe"
        ])

    def test_unhealthy_new_release_restores_previous(self):
        events = []
        with self.assertRaisesRegex(RuntimeError, "previous release restored"):
            deploy_agentops(actions(events, probe_results=(False, True)))
        self.assertEqual(events, [
            "stage", "activate", "publish", "renew", "probe",
            "restore", "renew", "probe",
        ])

    def test_unhealthy_rollback_fails_closed(self):
        events = []
        with self.assertRaises(ReleaseRecoveryError):
            deploy_agentops(actions(events, probe_results=(False, False)))
        self.assertEqual(events.count("restore"), 1)

    def test_stage_failure_never_touches_live_release(self):
        events = []
        with self.assertRaisesRegex(RuntimeError, "stage"):
            deploy_agentops(actions(events, fail_at="stage"))
        self.assertEqual(events, ["stage"])

    def test_partial_activation_attempts_rollback(self):
        events = []
        with self.assertRaisesRegex(RuntimeError, "previous release restored"):
            deploy_agentops(actions(events, fail_at="activate"))
        self.assertEqual(events, [
            "stage", "activate", "restore", "renew", "probe"
        ])
