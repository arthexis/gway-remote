import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from gway_remote.attempts import read_attempts
from gway_remote.best_effort import appliance_lock, execute, manual_execute
from gway_remote.reconcile import TARGETS

NOW = datetime(2026, 10, 9, 20, tzinfo=timezone.utc)
SHA = "a" * 40


class GitHub:
    def __init__(self):
        self.heads = {repo: SHA for _, repo in TARGETS}

    def get(self, path):
        for repo, sha in self.heads.items():
            if path == f"repos/{repo}/branches/main":
                return {"commit": {"sha": sha}}
            if path == f"repos/{repo}/commits/{sha}":
                return {"commit": {"committer": {"date": (NOW - timedelta(minutes=21)).isoformat()}}}
            if path == f"repos/{repo}/commits/{sha}/pulls":
                return [{"number": 1, "merged_at": "2026-10-09T19:00:00Z",
                         "merge_commit_sha": sha, "base": {"ref": "main", "repo": {"full_name": repo}},
                         "head": {"sha": "c" * 40, "repo": {"full_name": repo}}}]
            if path.startswith(f"repos/{repo}/actions/runs?"):
                return {"workflow_runs": [{
                    "event": "pull_request", "head_sha": "c" * 40, "pull_requests": [],
                    "created_at": (NOW - timedelta(minutes=21)).isoformat(),
                    "status": "completed", "conclusion": "success"}]}
        raise AssertionError(path)


class BestEffortTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise deployment orchestration, not host admission.
        # The deployment policy has its own dedicated denial/allowlist tests.
        admission = patch('gway_remote.deployment_policy.require_local_deployment', return_value=tuple(name for name, _ in TARGETS))
        admission.start()
        self.addCleanup(admission.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.client = GitHub()
        self.calls = []

    def installers(self, failing=()):
        def make(name):
            def deploy(sha):
                self.calls.append(name)
                if name in failing:
                    raise RuntimeError("simulated failure")
            return deploy
        return {name: make(name) for name, _ in TARGETS}

    def test_manual_all_reinstalls_every_ci_approved_head(self):
        first = execute(self.client, NOW, self.installers(), self.path, deploy_all=True)
        second = execute(self.client, NOW, self.installers(), self.path, deploy_all=True)
        self.assertEqual(first["decision"], "completed")
        self.assertEqual(second["decision"], "completed")
        self.assertEqual(self.calls, [name for name, _ in TARGETS] * 2)

    def test_manual_all_failure_identifies_component_and_continues(self):
        result = execute(self.client, NOW, self.installers(("ocpp-reports",)), self.path, deploy_all=True)
        self.assertEqual(result["decision"], "partial")
        failed = next(item for item in result["results"] if item["name"] == "ocpp-reports")
        self.assertEqual(failed["sha"], SHA)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("simulated failure", failed["reason"])
        self.assertEqual(self.calls, [name for name, _ in TARGETS])

    def test_manual_all_fetches_latest_main_head_each_invocation(self):
        execute(self.client, NOW, self.installers(), self.path, deploy_all=True)
        self.client.heads[TARGETS[0][1]] = "b" * 40
        result = execute(self.client, NOW, self.installers(), self.path, deploy_all=True)
        self.assertEqual(result["results"][0]["sha"], "b" * 40)

    def test_ordered_once_and_durable(self):
        result = execute(self.client, NOW, self.installers(), self.path)
        self.assertEqual(result["decision"], "completed")
        self.assertEqual(self.calls, [name for name, _ in TARGETS])
        self.assertEqual(execute(self.client, NOW, self.installers(), self.path)["decision"], "idle")
        self.assertEqual(len(self.calls), len(TARGETS))

    def test_failure_stops_batch_without_retry(self):
        execute(self.client, NOW, self.installers(("ocpp-reports",)), self.path)
        self.assertEqual(self.calls, [name for name, _ in TARGETS[:next(i for i, (name, _) in enumerate(TARGETS) if name == "ocpp-reports") + 1]])
        self.assertEqual(read_attempts(self.path)["ocpp-reports"]["status"], "failed")
        execute(self.client, NOW, self.installers(), self.path)
        self.assertEqual(self.calls, [name for name, _ in TARGETS])

    def test_crash_before_installer_is_not_retried(self):
        from gway_remote.attempts import mark
        mark("ocpp-csms", SHA, "started", self.path)
        execute(self.client, NOW, self.installers(), self.path)
        self.assertNotIn("ocpp-csms", self.calls)

    def test_shared_lock_blocks_concurrent_batch(self):
        with appliance_lock(self.path / "appliance.lock"):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                execute(self.client, NOW, self.installers(), self.path)

    def test_manual_reinstall_does_not_trigger_automatic_repeat(self):
        name = "ocpp-csms"
        result = manual_execute(self.client, name, SHA, self.installers()[name], self.path)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(read_attempts(self.path)[name]["status"], "installed")
        first = read_attempts(self.path)[name]["log"]
        self.assertEqual(manual_execute(self.client, name, SHA, self.installers()[name], self.path)["decision"], "completed")
        self.assertNotEqual(first, read_attempts(self.path)[name]["log"])
        execute(self.client, NOW, self.installers(), self.path)
        self.assertEqual(self.calls.count(name), 2)

    def test_explicit_ci_without_exclusive_publication(self):
        def check(*args):
            with appliance_lock(self.path / "appliance.lock"):
                return "success"
        with patch("gway_remote.github_state.ci_for_head", side_effect=check):
            name = "ocpp-csms"
            manual_execute(self.client, name, SHA, self.installers()[name], self.path)

    def test_concurrent_publication_during_planning_invalidates_auto_attempt(self):
        from gway_remote.github_state import collect
        from gway_remote.attempts import mark

        def raced(client, attempts):
            snapshot = collect(client, attempts)
            with appliance_lock(self.path / "appliance.lock"):
                mark(snapshot[0].name, SHA, "installed", self.path)
            return snapshot

        with patch("gway_remote.best_effort.collect", side_effect=raced):
            result = execute(self.client, NOW, self.installers(), self.path)
        self.assertEqual(result["decision"], "stale")
        self.assertEqual(self.calls, [])

    def test_newer_publication_during_manual_check_cannot_be_overwritten(self):
        from gway_remote.attempts import mark
        name = "ocpp-csms"

        def publish(*args):
            with appliance_lock(self.path / "appliance.lock"):
                mark(name, "b" * 40, "installed", self.path)
            return "success"

        with patch("gway_remote.github_state.ci_for_head", side_effect=publish):
            with self.assertRaisesRegex(RuntimeError, "publication changed"):
                manual_execute(self.client, name, SHA, self.installers()[name], self.path)
        self.assertFalse(self.calls)
        self.assertEqual(read_attempts(self.path)[name]["sha"], "b" * 40)

    def test_manual_deploy_rejects_non_main_sha(self):
        with self.assertRaisesRegex(ValueError, "current main"):
            manual_execute(self.client, "ocpp-csms", "b" * 40, self.installers()["ocpp-csms"], self.path)
        self.assertEqual(self.calls, [])

    def test_manual_deploy_respects_shared_lock(self):
        with appliance_lock(self.path / "appliance.lock"):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                manual_execute(self.client, "ocpp-csms", SHA, self.installers()["ocpp-csms"], self.path)

    def test_new_revision_is_eligible(self):
        execute(self.client, NOW, self.installers(), self.path)
        repo = TARGETS[0][1]
        self.client.heads[repo] = "b" * 40
        execute(self.client, NOW, self.installers(), self.path)
        self.assertEqual(self.calls[-1], "ocpp-csms")
        self.assertEqual(len(self.calls), len(TARGETS) + 1)


if __name__ == "__main__":
    unittest.main()
