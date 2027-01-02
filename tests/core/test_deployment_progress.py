"""Hermetic deployment lifecycle across the typed gateway and disposable receipts."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from gway_remote import deployment_progress as evidence, mcp_deployment_broker as broker
from gway_remote.watchtower_exec_auth import AuthorizedExecution
from gway_remote.watchtower_exec_transport import RequestLedger

SHA = "a" * 40
RID = "b" * 32
APP = "ocpp_reports"
NODE = "gway-002"
ARGS = dict(application=APP, node=NODE, principal="d" * 24, request_id=RID)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        runner = self.root / "runner"
        runner.write_text("unused")
        runner.chmod(0o700)
        self.opts = dict(state_dir=self.root, resolve=lambda _: {
            "schema": 1, "runner": str(runner), "checkout": str(self.root), "revision": SHA})
        self.jobs = broker.Jobs(self.root / "jobs.db")
        self.ledger = RequestLedger(self.root / "ledger.db")
        self.service = AuthorizedExecution(self.ledger, None, Mock(enabled=True), enabled=True)
        self.pinned = Mock()
        self.pinned.node.host_key_sha256 = "1" * 64
        self.pinned.invoke.side_effect = self.exchange
        self.spawn = Mock()
        for ctx in (patch("gway_remote.watchtower_exec_auth.pinned_transport", return_value=self.pinned),
                    patch.object(self.service, "_current_eligibility"),
                    patch.object(self.service, "deployment_preview", return_value={"revision": SHA}),
                    patch.object(self.service, "_feed_deployment"),
                    patch.object(self.service, "_deployment_notice"),
                    patch.object(broker, "_require_current_package"),
                    patch.object(broker, "_capture_cgroup", return_value=("/test", "boot", "ns")),
                    patch.object(broker, "_cleanup_evidence", return_value=True),
                    patch.object(broker.canary_deploy, "local", return_value=False)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def exchange(self, request):
        if request["operation"] == "deployment_run":
            receipt = broker.accept(APP, RID, expected_revision=request["expected_revision"],
                                    jobs=self.jobs, spawn=self.spawn, **self.opts)
        else:
            self.assertEqual(request["operation"], "deployment_status")
            receipt = broker.request_status(APP, RID, **self.opts)
        return {"node": NODE, "request_id": RID, "result": receipt}

    def poll(self):
        return self.service.deployment(**ARGS, status=True)["progress"]

    def work(self, observed=SHA, exit_code=0):
        run = broker.run

        def invoke(*args, **kwargs):
            self.assertEqual(self.poll()["phase"], "activating")
            return subprocess.CompletedProcess([], exit_code)

        def healthy(name):
            self.assertEqual(name, "ocpp-reports")
            self.assertEqual(self.poll()["phase"], "verifying")
            return True

        with patch.object(broker, "run", side_effect=lambda *a, **kw: run(*a, invoke=invoke, **kw)), \
                patch("gway_remote.status.installed_revision", side_effect=["e"*40, observed, observed]), \
                patch("gway_remote.health.component_health", side_effect=healthy) as probe:
            broker.worker(APP, RID, jobs=self.jobs, **self.opts)
            probe.assert_called_once()

    def test_queue_reconnect_verify_and_read_only_repeated_poll(self):
        first = self.service.deployment(**ARGS)
        self.assertEqual(first["progress"]["phase"], "queued")
        self.assertFalse(first["progress"]["mutated"])
        self.assertEqual(first["progress"]["selected_revision"], SHA)
        self.assertIsNone(first["progress"]["launcher_uid"])
        for error, reason in ((ConnectionError("/secret"), "connectivity"),
                              (subprocess.TimeoutExpired("/secret", 1), "timeout")):
            self.pinned.invoke.side_effect = error
            lost = self.poll()
            self.assertEqual((lost["outcome"], lost["reason"]), ("unknown", reason))
            self.assertNotIn("secret", json.dumps(lost))
            self.assertFalse(lost["retry_eligible"])
        self.pinned.invoke.side_effect = self.exchange
        self.work()
        terminal = self.poll()
        self.assertEqual(terminal["outcome"], "verified")
        self.assertEqual(terminal["installed_revision"], SHA)
        self.assertEqual(terminal["installed_revision_precision"], "full")
        self.assertEqual(terminal["revision_match"], "exact")
        self.assertEqual(terminal["launcher_uid"], os.geteuid())
        self.assertTrue(terminal["health"] and terminal["mutated"])
        self.assertGreaterEqual(terminal["elapsed_ms"], 0)
        self.assertEqual(terminal["repository"], "arthexis/ocpp-reports")
        self.assertEqual(terminal["repository_source"], "legacy")
        self.assertEqual(terminal["repository_match"], "unknown")
        with patch.object(broker, "_write_receipt") as write, \
                patch.object(self.ledger, "record_result_state") as update, \
                patch.object(evidence, "observe") as probe:
            self.assertEqual(self.poll(), terminal)
            self.assertEqual(self.poll(), terminal)
            write.assert_not_called()
            update.assert_not_called()
            probe.assert_not_called()
        self.spawn.assert_called_once()
        self.service.deployment_preview.assert_called_once()

    def test_status_retains_original_selection_when_live_declaration_moves(self):
        self.service.deployment(**ARGS)
        self.work()
        original = self.poll()
        # The deployment declaration and preview now represent a new release.
        # Status must not re-resolve it or overwrite the settled receipt.
        newer = "f" * 40
        declaration = self.opts["resolve"](APP)
        self.opts["resolve"] = lambda _: {**declaration, "revision": newer}
        self.service.deployment_preview.return_value = {"revision": newer}
        with patch.object(broker, "_write_receipt") as write:
            self.assertEqual(self.poll(), original)
            write.assert_not_called()
        self.assertEqual(original["selected_revision"], SHA)
        self.assertEqual(original["revision_match"], "exact")
        self.service.deployment_preview.assert_called_once()
        self.spawn.assert_called_once()

    def test_mismatched_active_revision_never_overwrites_authorized_pin(self):
        self.service.deployment(**ARGS)
        self.work("f"*40)
        result = self.poll()
        self.assertEqual((result["outcome"], result["reason"]), ("failed", "revision_mismatch"))
        self.assertEqual(result["authorized_revision"], SHA)
        self.assertEqual(result["installed_revision"], "f"*40)
        self.assertEqual(result["selected_revision"], SHA)
        self.assertEqual(result["revision_match"], "mismatch")

    def test_failed_installer_does_not_become_verified(self):
        self.service.deployment(**ARGS)
        self.work(exit_code=1)
        self.assertEqual(self.poll()["reason"], "installer")

    def test_capacity_and_busy_gate_no_runner(self):
        self.service.deployment(**ARGS)
        with patch.object(broker.canary_deploy, "publication_checks",
                          side_effect=RuntimeError("deployment deferred: SD saturated")), \
                patch.object(broker, "run") as runner:
            broker.worker(APP, RID, jobs=self.jobs, **self.opts)
            runner.assert_not_called()
        result = self.poll()
        self.assertEqual((result["outcome"], result["reason"]), ("deferred", "capacity"))
        self.assertFalse(result["mutated"])
        self.assertTrue(result["retry_eligible"])
        self.assertIsNone(result["launcher_uid"])
        self.assertEqual(evidence.failure(BlockingIOError()), "reservation")
        self.assertEqual(evidence.failure(FileNotFoundError()), "dependency")
        self.assertEqual(evidence.failure(PermissionError()), "permission")

    def test_absent_node_receipt_and_interrupted_worker(self):
        self.service.deployment(**ARGS)
        self.pinned.invoke.side_effect = None
        self.pinned.invoke.return_value = {"node": NODE, "request_id": RID,
                                           "error": "deployment_request_not_found"}
        self.assertEqual(self.poll()["outcome"], "absent")
        self.pinned.invoke.side_effect = self.exchange
        with patch.object(broker, "run", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            broker.worker(APP, RID, jobs=self.jobs, **self.opts)
        self.assertEqual(self.poll()["reason"], "interrupted")
        self.assertEqual(self.service.deployment(**ARGS)["status"], "dispatched")
        self.spawn.assert_called_once()

    def test_legacy_success_stale_or_untrusted_evidence_is_not_verification(self):
        receipt = {"state": "succeeded", "exit_code": 0, "reason": "/secret",
                   "cleanup_verified": True, "started_at": "2026-01-01T00:00:00Z",
                   "finished_at": "2026-01-01T00:00:10Z"}
        for extra in ({}, dict(health=True, installed_revision=SHA, observed_at="2025-01-01T00:00:00Z"),
                      dict(health=1, installed_revision=SHA, observed_at=receipt["started_at"])):
            row = {**receipt, **extra}
            result = evidence.progress(APP, SHA, row)
            self.assertEqual(result["outcome"], "unknown")
            self.assertNotIn("secret", json.dumps([result, evidence.public_receipt(row)]))
        self.assertEqual(result["elapsed_ms"], 10000)

    def test_lost_ack_then_status_without_second_dispatch(self):
        def drop_ack(request):
            self.exchange(request)
            raise TimeoutError("/private")

        self.pinned.invoke.side_effect = drop_ack
        response = self.service.deployment(**ARGS)
        self.assertEqual(response["status"], "uncertain")
        self.assertEqual(response["progress"]["reason"], "timeout")
        self.assertIsNone(response["progress"]["mutated"])
        self.pinned.invoke.side_effect = self.exchange
        self.assertEqual(self.poll()["phase"], "queued")
        self.work()
        with patch.object(broker, "_write_receipt") as write:
            with self.assertRaises(ValueError):
                broker.request_status(APP, "0"*32, **self.opts)
            write.assert_not_called()
        self.assertEqual(self.poll()["outcome"], "verified")
        self.spawn.assert_called_once()

    def test_denied_and_full_ledger_prevent_dispatch(self):
        with patch.object(self.service, "_current_eligibility", side_effect=PermissionError("/private")):
            with self.assertRaisesRegex(PermissionError, "^deployment_inventory_binding_denied$"):
                self.service.deployment(**ARGS)
        with patch("gway_remote.watchtower_exec_transport.MAX_RECORDS", 0):
            with self.assertRaisesRegex(PermissionError, "^deployment_capacity$"):
                self.service.deployment(**ARGS)
        self.pinned.invoke.assert_not_called()

    def test_drift_after_queue_is_recorded_without_mutation(self):
        self.service.deployment(**ARGS)
        declaration = self.opts["resolve"](APP)
        self.opts["resolve"] = lambda _: {**declaration, "revision": "f"*40}
        with self.assertRaises(PermissionError):
            broker.worker(APP, RID, jobs=self.jobs, **self.opts)
        result = self.poll()
        self.assertEqual(result["reason"], "revision_mismatch")
        self.assertFalse(result["mutated"])

    def test_workflow_attempt_and_short_revision_are_not_full_verification(self):
        start = evidence.stamp()
        with patch.dict("os.environ", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2"):
            for observed, health, outcome in ((SHA, True, "verified"), (SHA, False, "failed"),
                                               (SHA[:12], True, "unknown"), (None, True, "unknown")):
                result = evidence.batch_progress("ocpp-reports", SHA, start, "installed", {
                    "installed_revision": observed, "health": health, "observed_at": evidence.stamp()})
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual((result["workflow_run_id"], result["workflow_attempt"]), ("123", "2"))

    def test_blocked_selection_is_not_authorization_or_invocation(self):
        result = evidence.batch_progress("gway-lcd-sound", SHA, evidence.stamp(),
                                         "blocked", reason="dependency")
        self.assertEqual(result["selected_revision"], SHA)
        self.assertIsNone(result["authorized_revision"])
        self.assertIsNone(result["launcher_uid"])
        self.assertEqual(result["revision_match"], "unknown")

    def test_terminal_outcome_follows_correlated_immutable_selection(self):
        start = "2026-01-01T00:00:00Z"
        receipt = dict(state="succeeded", started_at=start, activation_at=start,
                       verification_at=start, observed_at=start, finished_at=start,
                       installed_revision=SHA, health=True, cleanup_verified=True,
                       exit_code=0)
        newer = "f" * 40
        cases = (
            (SHA, None, {}, "verified", "exact"),
            (SHA, SHA, {"revision": SHA}, "verified", "exact"),
            (SHA, newer, {"revision": newer}, "failed", "mismatch"),
            (newer, SHA, {"revision": SHA}, "failed", "exact"),
            (SHA, SHA, {"revision": newer}, "failed", "exact"),
            (SHA, "not-a-revision", {}, "failed", "unknown"),
            (None, SHA, {"revision": SHA}, "verified", "exact"),
            (None, SHA, {}, "unknown", "exact"),
            (None, SHA, {"revision": newer}, "failed", "exact"),
            (None, SHA, {"revision": SHA, "cleanup_verified": False}, "unknown", "exact"),
            (None, SHA, {"revision": SHA, "health": False}, "failed", "exact"),
            (None, SHA, {"revision": SHA, "installed_revision": SHA[:12]}, "unknown", "prefix_only"),
        )
        for legacy, selection, changes, outcome, match in cases:
            with self.subTest(legacy=legacy, selection=selection, changes=changes):
                result = evidence.progress(APP, legacy, {**receipt, **changes},
                                           selected_revision=selection)
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["revision_match"], match)
                self.assertFalse(result["retry_eligible"])
                if outcome == "verified":
                    self.assertEqual(result["installed_revision"], result["selected_revision"])

    def test_repository_neutral_read_only_evidence(self):
        now = "2026-01-01T00:00:00Z"
        repo = "example-org/example-app"
        row = dict(state="succeeded", started_at=now, activation_at=now,
                   verification_at=now, observed_at=now, finished_at=now,
                   revision=SHA, installed_revision=SHA, health=True,
                   cleanup_verified=True, exit_code=0, repository=repo)
        report = evidence.progress("unmapped", None, row, selected_revision=SHA,
                                   selected_repository=repo)
        self.assertEqual(report["repository"], repo)
        self.assertEqual(report["repository_source"], "request")
        self.assertEqual(report["repository_match"], "exact")
        self.assertEqual(report["outcome"], "verified")
        for actual in (None, "another/repo", "https://secret.example/other",
                       "../path"):
            with self.subTest(actual=actual):
                wrong = dict(row, repository=actual)
                result = evidence.progress("unmapped", None, wrong, selected_revision=SHA,
                                           selected_repository=repo)
                self.assertNotEqual(result["outcome"], "verified")
                self.assertFalse(result["retry_eligible"])
                self.assertNotIn("secret.example", json.dumps(result))
        for name in ("Example-Org/.github", "example-org/_private"):
            named = evidence.progress("unmapped", None, dict(row, repository=name),
                                      selected_revision=SHA, selected_repository=name)
            self.assertEqual(named["repository"], name.lower())
            self.assertEqual(named["outcome"], "verified")
        result = evidence.progress("unmapped", None, {k: v for k, v in row.items()
                                    if k != "repository"}, selected_revision=SHA,
                                    selected_repository=repo)
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(result["repository_match"], "unknown")

    def test_invalid_explicit_repository_never_falls_back_to_legacy(self):
        result = evidence.batch_progress("ocpp-reports", SHA, evidence.stamp(), "blocked",
                                         selected_repository="https://secret.example/path")
        self.assertIsNone(result["repository"])
        self.assertEqual(result["repository_source"], "unknown")
        self.assertEqual(result["outcome"], "rejected")
        self.assertNotIn("secret.example", json.dumps(result))

    def test_lcd_prefix_is_not_exact_or_verified(self):
        start = evidence.stamp()
        result = evidence.batch_progress("gway-lcd-sound", SHA, start, "installed", {
            "installed_revision": SHA[:12], "health": True, "observed_at": evidence.stamp()
        }, launcher_uid=1000)
        self.assertEqual(result["installed_revision"], SHA[:12])
        self.assertEqual(result["selected_revision"], SHA)
        self.assertEqual(result["installed_revision_precision"], "prefix")
        self.assertEqual(result["revision_match"], "prefix_only")
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(result["launcher_uid"], 1000)

    def test_legacy_and_invalid_uid_remain_unknown(self):
        for uid in (None, True, -1, 2**32, "1000", "private"):
            row = {"state": "succeeded", "launcher_uid": uid}
            self.assertIsNone(evidence.progress(APP, SHA, row)["launcher_uid"])
            self.assertNotIn("launcher_uid", evidence.public_receipt(row))
        self.assertEqual(evidence.public_receipt({"launcher_uid": 0})["launcher_uid"], 0)

    def test_pointer_change_invalidates_probe(self):
        with patch.object(evidence, "installed", side_effect=[SHA, "d"*40]), \
                patch("gway_remote.health.component_health", return_value=True):
            result = evidence.observe(APP)
        self.assertIsNone(result["installed_revision"])
        self.assertIsNone(result["health"])

    def test_failure_publishing_batch_receipt_cannot_claim_no_mutation(self):
        from gway_remote import best_effort as batch

        name = "ocpp-reports"
        installer = Mock()
        with patch("gway_remote.deployment_policy.require_local_deployment", return_value=[name]), \
                patch.object(batch, "main_head", return_value=SHA), \
                patch.object(batch, "ci_for_head", return_value="success"), \
                patch.object(batch, "canary_health"), patch.object(batch, "DeploymentSound"), \
                patch.object(batch, "installation_finished", return_value={}), \
                patch.object(batch, "mark", side_effect=[None, OSError("/private")]):
            result = batch.execute(None, None, {name: installer}, self.root,
                                   deploy_all=True, target=name)
        installer.assert_called_once_with(SHA)
        row = result["results"][0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["progress"]["outcome"], "unknown")
        self.assertIsNone(row["progress"]["mutated"])
        self.assertFalse(row["progress"]["retry_eligible"])
        self.assertNotIn("/private", json.dumps(row))
