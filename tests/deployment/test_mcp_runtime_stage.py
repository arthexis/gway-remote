"""Pinned standalone MCP runtime packaging, without root or service actions."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("mcp_stage", ROOT / "scripts/stage-mcp-runtime.py")
STAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STAGE)


class MCPRuntimeStageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.prefix = self.root / "installed"
        subprocess.run(["git", "init", "-q", str(self.source)], check=True)
        package = self.source / "gway_remote"
        package.mkdir()
        (package / "__init__.py").write_text("")
        for module in ("mcp_http", "mcp_bearer_gateway", "mcp_link_http", "periodic_execution_health", "agentops_coordination", "agentops_status_channel"):
            (package / (module + ".py")).write_text("print('pinned-runtime')\n")
        (package / "watchtower_exec_update_gate.py").write_text("# fixture\n")
        units = self.source / "deploy/mcp-bearer"
        units.mkdir(parents=True)
        (units / "test.service").write_text("[Service]\n")
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test", "-c",
                        "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True)
        self.sha = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()

    def test_boot_recovery_unit_is_bounded_and_journal_conditioned(self):
        unit = (ROOT / "deploy/mcp-bearer/gway-mcp-boot-reconciliation.service").read_text()
        self.assertIn("ConditionPathExists=/opt/gway-mcp/.runtime-transition.json", unit)
        self.assertIn("Type=oneshot", unit)
        self.assertIn("TimeoutStartSec=240s", unit)
        self.assertIn("--reconcile-watchtower", unit)
        self.assertNotIn("Restart=", unit)
        self.assertNotIn("OnCalendar=", unit)

    def test_inspection_reads_journal_without_touching_recovery_or_leaking_token(self):
        import hashlib
        self.prefix.mkdir()
        previous, target, token = "a" * 40, "b" * 40, "c" * 32
        lock = self.root / "deployment.lock"
        lock.touch(mode=0o600)
        (self.prefix / STAGE.LOCK).touch(mode=0o600)
        (self.prefix / "current").symlink_to("releases/" + previous)
        (self.prefix / STAGE.JOURNAL).touch(mode=0o600)
        before = sorted(self.prefix.iterdir())
        for phase in ("prepared", "compatible", "frozen", "verified"):
            with self.subTest(phase=phase):
                record = {"supervised": True, "phase": phase, "token": token,
                          "previous": previous, "target": target, "selected": previous,
                          "digests": {previous: "d" * 64, target: "e" * 64},
                          "units": dict.fromkeys(STAGE.UNIT_MODULES, "private fixture"),
                          "auxiliary": ["coordination"]}
                STAGE.write_journal(self.prefix, record)
                journal = self.prefix / STAGE.JOURNAL
                raw = journal.read_bytes()
                with (patch.object(STAGE, "configured_deployment_lock", return_value=(lock, os.geteuid())),
                      patch.object(STAGE, "recovery_invocation", return_value={"result": "exit-code"}),
                      patch.object(STAGE, "validate_runtime_manifests"),
                      patch.object(STAGE, "verify_processes"),
                      patch.object(STAGE, "verify_watchtower_http", side_effect=RuntimeError("private fixture")),
                      patch.object(STAGE, "inspect_fence", side_effect=["owned", "foreign"]),
                      patch.object(STAGE.pwd, "getpwnam", return_value=Mock(pw_uid=1001)),
                      patch.object(STAGE, "snapshot_units", return_value=record["units"]),
                      patch.object(STAGE, "transition_locked") as transition):
                    report = STAGE.inspect_watchtower(self.prefix, self.root, self.root / "config")
                    transition.assert_not_called()
                self.assertEqual(report["correlation_sha256"], hashlib.sha256(token.encode()).hexdigest())
                self.assertEqual(report["phase"], phase)
                self.assertEqual(report["pointer"], previous)
                self.assertEqual(report["loopback_health"], "failed")
                self.assertEqual(report["fences"], {"primary": "owned", "coordination": "foreign"})
                self.assertNotIn(token, json.dumps(report))
                self.assertNotIn("private fixture", json.dumps(report))
                self.assertEqual(journal.read_bytes(), raw)
                self.assertEqual(sorted(self.prefix.iterdir()), before)
        with (patch.object(STAGE, "configured_deployment_lock", return_value=(lock, os.geteuid())),
              patch.object(STAGE, "recovery_invocation", return_value={}),
              STAGE.existing_deployment_lock(lock, os.geteuid())):
            report = STAGE.inspect_watchtower(self.prefix, self.root, self.root / "config")
            self.assertEqual(report["blocked"], "deployment_lock_busy")

    def test_inspection_invocation_filters_errors_and_has_journal_fallback(self):
        invocation = "a" * 32
        output = [
            "InvocationID=\nResult=exit-code\nExecMainStatus=1\n",
            json.dumps({"_SYSTEMD_INVOCATION_ID": invocation}) + "\n",
            "watchtower_recovery_phase frozen\n"
            "RuntimeError: runtime manifest changed\n"
            "PermissionError: secret fixture contents\n"
            "watchtower_recovery_phase frozen private fixture\n",
        ]
        with patch.object(STAGE.subprocess, "run", side_effect=[
                Mock(stdout=text) for text in output]) as run:
            result = STAGE.recovery_invocation()
        self.assertEqual(result, {"result": "exit-code", "exit_status": 1,
                                 "invocation": invocation, "phase": "frozen",
                                 "failure": "manifest_mismatch"})
        self.assertIn("_SYSTEMD_INVOCATION_ID=" + invocation, run.call_args.args[0])

    def test_inspection_projects_supervisor_failures_without_raw_results(self):
        attempt, invocation = "a" * 32, "b" * 32
        raw = [
            f"gway_mcp_transaction {attempt} configuration",
            f"gway_mcp_transaction {attempt} ansible",
            "TASK [Journal exact releases and guard incompatible transitions] ****",
            'fatal: [localhost]: FAILED! => {"censored":"private fixture"}',
            "TASK [Report only validated gateway admission diagnostics] ****",
            'fatal: [localhost]: FAILED! => {"msg":"watchtower_gate freeze ledger_busy","cmd":"private fixture"}',
            "TASK [secret dynamic fixture] ****",
            'fatal: [localhost]: FAILED! => {"msg":"secret diagnostic fixture"}',
        ]
        row = json.dumps({"MESSAGE": raw[1], "_SYSTEMD_INVOCATION_ID": invocation})
        with patch.object(STAGE.subprocess, "run", side_effect=[
                Mock(stdout=row), Mock(stdout="\n".join(raw))]) as query:
            result = STAGE.inspect_supervisor()
        self.assertEqual(result, {"attempt": attempt, "phase": "ansible", "failures": [
            {"task": "Journal exact releases and guard incompatible transitions", "code": "task_failed"},
            {"task": "Report only validated gateway admission diagnostics", "code": "gate_freeze_ledger_busy"},
            {"task": None, "code": "task_failed"},
        ]})
        self.assertNotIn("fixture", json.dumps(result))
        self.assertIn("_SYSTEMD_INVOCATION_ID=" + invocation, query.call_args.args[0])
        with self.assertRaisesRegex(ValueError, "mixed"):
            STAGE.supervisor_evidence(raw + ["gway_mcp_transaction " + "c" * 32 + " complete"],
                                      attempt, set())

    def test_supervisor_uses_unit_index_without_invocation_and_rejects_truncation(self):
        attempt = "1" * 32
        origin = f"gway_mcp_transaction {attempt} configuration"
        marker = f"gway_mcp_transaction {attempt} ansible"
        scripts = [
            (origin + "\n" + marker, {"attempt": attempt, "phase": "ansible", "failures": []}),
            (marker, {"status": "attempt_start_unavailable", "attempt": attempt, "phase": "ansible"}),
        ]
        for raw, expected in scripts:
            with self.subTest(raw=raw), patch.object(STAGE.subprocess, "run", side_effect=[
                    Mock(stdout=json.dumps({"MESSAGE": marker})), Mock(stdout=raw)]) as query:
                self.assertEqual(STAGE.inspect_supervisor(), expected)
                self.assertIn("--unit=gway-mcp-transaction.service", query.call_args.args[0])

    def test_inspection_checks_active_runtime_after_journal_archived(self):
        self.prefix.mkdir()
        revision = "d" * 40
        (self.prefix / "current").symlink_to("releases/" + revision)
        (self.prefix / STAGE.LOCK).touch(mode=0o600)
        lock = self.root / "deploy.lock"
        lock.touch(mode=0o600)
        with (patch.object(STAGE, "configured_deployment_lock", return_value=(lock, os.geteuid())),
              patch.object(STAGE, "recovery_invocation", return_value={}),
              patch.object(STAGE, "inspect_supervisor", return_value={"phase": "ansible"}),
              patch.object(STAGE, "verify_watchtower_http"),
              patch.object(STAGE, "verify_processes") as processes,
              patch.object(STAGE, "watchtower_release_digest", side_effect=["digest", "digest", "digest", "changed"])):
            report = STAGE.inspect_watchtower(self.prefix, self.root, self.root / "policy")
            self.assertEqual(report["journal"], "absent")
            self.assertEqual(report["pointer"], revision)
            self.assertEqual(report["active_runtime"], "verified")
            self.assertEqual(processes.call_count, 2)
            report = STAGE.inspect_watchtower(self.prefix, self.root, self.root / "policy")
            self.assertEqual(report["blocked"], "active_runtime_unverified")
            self.assertNotIn("active_runtime", report)

    def test_inspection_connection_preserves_ledger_bytes(self):
        import sqlite3
        parent = self.root / "protected"
        parent.mkdir(mode=0o700)
        path = parent / "fixture.db"
        token = "a" * 32
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE request_admission_gate (token TEXT)")
            db.execute("INSERT INTO request_admission_gate VALUES (?)", (token,))
        path.chmod(0o600)
        before = path.read_bytes()
        self.assertEqual(STAGE.inspect_fence(path, "request_admission_gate", token, os.geteuid()), "owned")
        self.assertEqual(STAGE.inspect_fence(path, "request_admission_gate", "b" * 32, os.geteuid()), "foreign")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(parent.iterdir()), [path])

    def test_supervised_handoff_releases_controller_lock(self):
        wrapper = (ROOT / "deploy.sh").read_text()
        self.assertIn('watchtower_mcp_transaction "$ROOT" "$revision"', wrapper)
        deploy = (ROOT / "scripts/watchtower-mcp-transaction.sh").read_text()
        start = deploy.index("sudo -n /usr/bin/systemd-run --unit=gway-mcp-transaction")
        self.assertLess(deploy.index("exec 9>&-"), start)
        self.assertIn("--property=OnFailure=gway-mcp-boot-reconciliation.service", deploy)
        self.assertIn("--property=KillMode=control-group", deploy)
        self.assertIn("--property=RuntimeMaxSec=900s", deploy)
        self.assertIn("--supervised-deploy", deploy)
        self.assertGreater(deploy.index("operator_deploy_lock_acquire existing", start), start)

    def test_phase_reconciliation_reuses_rollback_and_finish(self):
        self.prefix.mkdir()
        previous, target = "a" * 40, "b" * 40
        for phase in ("frozen", "compatible"):
            record = {"supervised": True, "phase": phase, "token": "c" * 32, "previous": previous,
                      "target": target, "selected": previous,
                      "digests": {previous: "digest", target: "digest"},
                      "units": dict.fromkeys(STAGE.UNIT_MODULES, "original")}
            calls = Mock()
            STAGE.write_journal(self.prefix, record)
            raw = (self.prefix / STAGE.JOURNAL).read_bytes()
            with patch.object(STAGE, "read_journal", return_value=record), \
                    patch.object(STAGE, "verify_release", return_value="digest"), \
                    patch.object(STAGE, "transition_locked", calls.transition_locked), \
                    patch.object(STAGE.subprocess, "run", calls.run), \
                    patch.object(STAGE, "recovery_receipt", calls.receipt):
                self.assertTrue(STAGE.reconcile_watchtower(self.prefix, self.root))
            import hashlib
            archive = self.prefix / ".runtime-recovery-receipts" / (hashlib.sha256(raw).hexdigest() + ".json")
            self.assertEqual(archive.read_bytes(), raw)
            self.assertEqual([c[0] for c in calls.mock_calls],
                             ["transition_locked", "run", "run", "run", "run", "transition_locked", "receipt"])
            commands = [call.args[0] for call in calls.run.call_args_list]
            self.assertEqual(commands[0][1], "daemon-reload")
            self.assertEqual(commands[1][2:], ["/usr/local/libexec/gway-mcp-writer-policy",
                                              "--restore", "gateway", "link"])
            self.assertEqual([cmd[1] for cmd in commands[2:]], ["restart", "restart"])
            self.assertEqual(calls.transition_locked.call_args_list[0].args[:4],
                             (self.prefix, "rollback", previous, record["token"]))
            self.assertEqual(calls.transition_locked.call_args_list[1].args[:4],
                             (self.prefix, "finish", previous, record["token"]))

    def test_verified_reconciliation_never_reselects_or_restarts(self):
        self.prefix.mkdir()
        target = "b" * 40
        record = {"supervised": True, "phase": "verified", "token": "c" * 32, "previous": "a" * 40,
                  "target": target, "selected": target, "digests": {target: "digest"},
                  "units": dict.fromkeys(STAGE.UNIT_MODULES, "original")}
        with patch.object(STAGE, "read_journal", return_value=record), \
                patch.object(STAGE, "verify_release", return_value="digest"), \
                patch.object(STAGE, "current_revision", return_value=target), \
                patch.object(STAGE, "transition_locked") as transition, \
                patch.object(STAGE.subprocess, "run") as run:
            self.assertTrue(STAGE.reconcile_watchtower(self.prefix, self.root))
            transition.assert_called_once_with(self.prefix, "finish", target, record["token"],
                                               verified=True, unit_root=self.root)
            run.assert_not_called()

    def test_failed_recovery_health_retains_fence_and_can_retry(self):
        from gway_remote.watchtower_exec_transport import RequestLedger
        from gway_remote.watchtower_exec_update_gate import transition_all
        units = self.root / "units"
        units.mkdir()
        for name in STAGE.UNIT_MODULES:
            (units / name).write_text("original")
            (units / name).chmod(0o644)
            (self.source / "deploy/mcp-bearer" / name).write_text("original")
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qm", "units"], check=True)
        revision = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"],
                                           text=True).strip()
        STAGE.stage(self.source, revision, self.prefix)
        token = "f" * 32
        ledger = RequestLedger(self.root / "requests.sqlite3")

        def gate(prefix, record, operation):
            return transition_all(ledger, {}, operation, record["token"])

        with patch.object(STAGE, "gate_call", gate), patch.object(STAGE, "verify_processes"), \
                patch.object(STAGE.subprocess, "run") as service, \
                patch.object(STAGE, "verify_watchtower_http", side_effect=[RuntimeError("unhealthy"), None]), \
                patch.object(STAGE, "recovery_receipt") as receipt:
            STAGE.transition(self.prefix, "begin", revision, token, previous=revision, unit_root=units,
                             maintenance_transition=True, supervised=True)
            journal = self.prefix / STAGE.JOURNAL
            raw = journal.read_bytes()
            record = STAGE.read_journal(self.prefix)
            del record["supervised"]
            STAGE.write_journal(self.prefix, record)
            with self.assertRaisesRegex(RuntimeError, "operator review"):
                STAGE.reconcile_watchtower(self.prefix, units)
            journal.write_bytes(raw)
            name = next(iter(STAGE.UNIT_MODULES))
            (units / name).write_text("foreign")
            with self.assertRaisesRegex(RuntimeError, "unrecognized service unit"):
                STAGE.reconcile_watchtower(self.prefix, units)
            self.assertEqual((units / name).read_text(), "foreign")
            service.assert_not_called()
            (units / name).write_text("original")
            with self.assertRaisesRegex(RuntimeError, "unhealthy"):
                STAGE.reconcile_watchtower(self.prefix, units)
            self.assertEqual(journal.read_bytes(), raw)
            self.assertTrue(ledger.transition_owner_status(token)["frozen"])
            receipt.assert_called_once_with(token, "rollback_unhealthy")
            self.assertTrue(STAGE.reconcile_watchtower(self.prefix, units))
            self.assertFalse(ledger.transition_owner_status(token)["frozen"])
            self.assertFalse(journal.exists())
            self.assertFalse(STAGE.reconcile_watchtower(self.prefix, units))

    def test_surviving_gate_helper_retains_read_only_runtime_lock(self):
        import fcntl
        self.prefix.mkdir()
        record = {"target": self.sha, "token": "a" * 32, "supervised": True}
        children = []

        def spawn(argv, **options):
            self.assertNotIn(record["token"], argv)
            self.assertEqual(options["input"], record["token"])
            fd, = options["pass_fds"]
            self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
            children.append(subprocess.Popen(["/usr/bin/cat"], stdin=subprocess.PIPE,
                                             pass_fds=(fd,)))
            return subprocess.CompletedProcess(argv, 0, "{}", "")

        try:
            with STAGE.transition_lock(self.prefix), patch.object(STAGE.pwd, "getpwnam",
                    return_value=Mock(pw_uid=1001, pw_gid=1001)), \
                    patch.object(STAGE.subprocess, "run", side_effect=spawn):
                STAGE.gate_call(self.prefix, record, "owner")
            with self.assertRaises(BlockingIOError):
                STAGE.reconcile_watchtower(self.prefix, self.root)
        finally:
            for child in children:
                child.communicate(timeout=5)
        self.assertFalse(STAGE.reconcile_watchtower(self.prefix, self.root))

    def test_recovery_policy_refuses_symlink(self):
        policy = self.root / "policy.json"
        policy.symlink_to(self.root / "missing.json")
        with self.assertRaises(PermissionError):
            STAGE.configured_deployment_lock(policy)

    def test_reconciliation_respects_existing_deployment_lock(self):
        lock = self.root / "deploy.lock"
        lock.touch(mode=0o600)
        with patch.object(STAGE, "reconcile_abandoned_preparation", return_value=True) as recover:
            with STAGE.existing_deployment_lock(lock, os.geteuid()):
                with self.assertRaises(BlockingIOError):
                    STAGE.reconcile_with_deployment_lock(
                        self.prefix, self.root, lock, os.geteuid())
            recover.assert_not_called()
            self.assertTrue(STAGE.reconcile_with_deployment_lock(
                self.prefix, self.root, lock, os.geteuid()))
            recover.assert_called_once_with(self.prefix, self.root)

    def test_reconciliation_refuses_missing_or_unsafe_deployment_lock(self):
        lock = self.root / "deploy.lock"
        with patch.object(STAGE, "reconcile_abandoned_preparation") as recover:
            with self.assertRaises(FileNotFoundError):
                STAGE.reconcile_with_deployment_lock(
                    self.prefix, self.root, lock, os.geteuid())
            self.assertFalse(lock.exists())
            lock.touch(mode=0o600)
            lock.chmod(0o644)
            with self.assertRaises(PermissionError):
                STAGE.reconcile_with_deployment_lock(
                    self.prefix, self.root, lock, os.geteuid())
            recover.assert_not_called()

    def test_abandoned_preparation_reconciliation_is_phase_bound(self):
        self.prefix.mkdir()
        for record in (None, {"phase": "prepared", "units": {}},
                       {"phase": "prepared", "units": dict.fromkeys(STAGE.UNIT_MODULES, "legacy")},
                       {"phase": "frozen", "units": {"unit": "snapshot"}},
                       {"phase": "compatible", "units": {"unit": "snapshot"}},
                       {"phase": "verified", "units": {"unit": "snapshot"}}):
            with self.subTest(record=record), patch.object(
                    STAGE, "read_journal", return_value=record), patch.object(
                    STAGE, "recover_prepared_locked") as recover:
                if record is None:
                    self.assertFalse(STAGE.reconcile_abandoned_preparation(
                        self.prefix, self.root))
                else:
                    with self.assertRaises(RuntimeError):
                        STAGE.reconcile_abandoned_preparation(self.prefix, self.root)
                recover.assert_not_called()

    def test_abandoned_preparation_reuses_original_recovery(self):
        self.prefix.mkdir()
        record = {"phase": "prepared", "supervised": True,
                  "units": dict.fromkeys(STAGE.UNIT_MODULES, "snapshot")}
        with patch.object(STAGE, "read_journal", return_value=record), patch.object(
                STAGE, "recover_prepared_locked") as recover:
            self.assertTrue(STAGE.reconcile_abandoned_preparation(self.prefix, self.root))
            recover.assert_called_once_with(self.prefix, record, self.root)

    def test_abandoned_preparation_defers_while_transition_locked(self):
        self.prefix.mkdir()
        with STAGE.transition_lock(self.prefix), patch.object(
                STAGE, "recover_prepared_locked") as recover:
            with self.assertRaises(BlockingIOError):
                STAGE.reconcile_abandoned_preparation(self.prefix, self.root)
            recover.assert_not_called()

    def test_profile_mode_requires_both_immutable_release_declarations(self):
        previous = "a" * 40
        target = "b" * 40
        for rev in (previous, target):
            pkg = self.prefix / "releases" / rev / "gway_remote"
            pkg.mkdir(parents=True)
            (pkg / "node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg / "watchtower_exec_transport.py").write_text("WATCHTOWER_PROFILE_LEDGER_VERSION = 2\n")
        record = {"previous": previous, "target": target, "token": "c"*32}
        self.assertTrue(STAGE.profile_transition(self.prefix, record))
        self.assertTrue(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"legacy_rollback_ready": True}))
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"profile_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertIn("--profile-aware", run.call_args.args[0])
        (self.prefix / "releases" / previous / "gway_remote" /
            "watchtower_exec_transport.py").write_text("# legacy\n")
        self.assertFalse(STAGE.profile_transition(self.prefix, record))
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"legacy_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertNotIn("--profile-aware", run.call_args.args[0])

    def test_memory_epoch_upgrade_is_not_live_compatible_or_downgradable(self):
        previous, target = "a"*40, "b"*40
        for rev, version, epoch in ((previous,2,1),(target,3,2)):
            pkg = self.prefix / "releases" / rev / "gway_remote"
            pkg.mkdir(parents=True)
            (pkg/"__init__.py").write_text(f"LIVE_PACKAGE_COMPATIBILITY = {epoch}\n")
            (pkg/"node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg/"watchtower_exec_transport.py").write_text(f"WATCHTOWER_PROFILE_LEDGER_VERSION = {version}\n")
        record = {"previous":previous,"target":target}
        self.assertTrue(STAGE.profile_transition(self.prefix,record))
        self.assertFalse(STAGE.compatible_transition(self.prefix,record))
        reverse = {"previous":target,"target":previous}
        self.assertFalse(STAGE.profile_transition(self.prefix,reverse))
        self.assertFalse(STAGE.compatible_transition(self.prefix,reverse))
        self.assertTrue(STAGE.memory_admission_transition(self.prefix, record))
        self.assertFalse(STAGE.memory_admission_transition(self.prefix, reverse))
        record.update(token="c"*32, auxiliary=[])
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        self.assertTrue(STAGE.transition_ready(self.prefix, record, {"memory_forward_ready": True}))
        for operation in ("owner", "freeze", "status", "thaw"):
            with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, '{"profile_rollback_ready": true}', "")) as run:
                STAGE.gate_call(self.prefix, record, operation)
                self.assertIn("--primary-only", run.call_args.args[0])
                self.assertEqual("--memory-forward" in run.call_args.args[0], operation != "owner")
        # An existing journal with acquired auxiliary membership is not
        # silently reinterpreted as a primary-only transition.
        record["auxiliary"] = ["coordination"]
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"profile_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertNotIn("--primary-only", run.call_args.args[0])


    def test_gate_call_renders_only_validated_failure_reports(self):
        token = "a" * 32
        record = {"target": self.sha, "token": token}
        report = dict(schema="watchtower-gate-failure/v1", reason="drain_blocked",
                      dispatching=1, profile_bindings=0, periodic_inflight=0)
        cases = (
            (78, json.dumps(report), "drain_blocked dispatching=1 profile_bindings=0 periodic_inflight=0"),
            (78, json.dumps({**report, "dispatching": True}), "invalid_failure_report"),
            (78, json.dumps({**report, "profile_bindings": 10**10}), "invalid_failure_report"),
            (78, json.dumps({**report, "token": token}), "invalid_failure_report"),
            (78, json.dumps({**report, "reason": [token]}), "invalid_failure_report"),
            (78, token * 40, "invalid_failure_report"),
            (1, token, "helper_exit_failed"),
            (0, json.dumps(report), "invalid_helper_output"),
        )
        for rc, output, detail in cases:
            with self.subTest(detail=detail, rc=rc):
                result = subprocess.CompletedProcess([token], rc, output, token)
                with patch.object(STAGE.subprocess, "run", return_value=result):
                    with self.assertRaises(STAGE.GateCallError) as failure:
                        STAGE.gate_call(self.prefix, record, "freeze")
                self.assertEqual(str(failure.exception), f"watchtower_gate freeze {detail}")
                self.assertNotIn(token, str(failure.exception))

    def test_gate_call_distinguishes_timeout_without_exposing_subprocess_data(self):
        token = "a" * 32
        error = subprocess.TimeoutExpired([token], 15, output=token, stderr=token)
        with patch.object(STAGE.subprocess, "run", side_effect=error):
            with self.assertRaisesRegex(STAGE.GateCallError, "^watchtower_gate owner helper_timeout$"):
                STAGE.gate_call(self.prefix, {"target": self.sha, "token": token}, "owner")

    def test_stages_exact_committed_package_and_importable_launcher(self):
        (self.source / "gway_remote/mcp_http.py").write_text("raise RuntimeError('dirty')\n")
        (self.source / "gway_remote/untracked.py").write_text("secret = True\n")
        release = STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((release / "gway_remote/untracked.py").exists())
        output = subprocess.check_output(["/usr/bin/python3", "-I", str(self.prefix / "current/run.py"), "mcp_http"], text=True)
        self.assertEqual(output.strip(), "pinned-runtime")
        manifest = json.loads((release / "manifest.json").read_text())
        self.assertEqual(manifest["revision"], self.sha)
        self.assertIn("gway_remote/mcp_http.py", manifest["sha256"])
        self.assertIn("gway_remote/agentops_coordination.py", manifest["sha256"])
        self.assertIn("gway_remote/agentops_status_channel.py", manifest["sha256"])
        output = subprocess.check_output(["/usr/bin/python3", "-I",
            str(self.prefix / "current/run.py"), "agentops_status_channel"], text=True)
        self.assertEqual(output.strip(), "pinned-runtime")
        self.assertEqual(release.stat().st_mode & 0o777, 0o755)
        self.assertEqual((release / "gway_remote").stat().st_mode & 0o777, 0o755)
        self.assertFalse((self.prefix / "previous").exists())

    def test_privileged_stager_leaves_operator_checkout_unchanged(self):
        # Run a fresh isolated interpreter, not STAGE.stage in the test
        # process (which may already have imported the shared helper).
        scripts = self.source / "scripts"
        scripts.mkdir()
        stager = scripts / "stage-mcp-runtime.py"
        stager.write_bytes((ROOT / "scripts/stage-mcp-runtime.py").read_bytes())
        helper = self.source / "gway_remote/release_artifacts.py"
        helper.write_bytes((ROOT / "gway_remote/release_artifacts.py").read_bytes())
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qm", "stager"], check=True)
        sha = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"],
                                      text=True).strip()
        for _ in range(2):
            subprocess.run(["/usr/bin/python3", "-I", str(stager), "--source", str(self.source),
                            "--revision", sha, "--prefix", str(self.prefix), "--stage-only"],
                           check=True, capture_output=True, text=True)
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(self.source), "status", "--porcelain", "--untracked-files=all"]), b"")
            self.assertFalse(list(self.source.rglob("__pycache__")))
            self.assertFalse(list(self.source.rglob("*.pyc")))
            self.assertFalse((self.prefix / "current").exists())
            self.assertEqual(json.loads((self.prefix / "releases" / sha / "manifest.json").read_text())["revision"], sha)

    def test_failed_supervisor_records_only_fixed_fields_and_preserves_exception(self):
        attempt = "b" * 32
        error = subprocess.CalledProcessError(2, ["private argv"], output=b"private output")

        def fail(*args):
            STAGE.supervisor_phase("ansible")
            raise error

        with (patch.dict(os.environ, {"GWAY_MCP_TRANSACTION_ATTEMPT": attempt}),
              patch("sys.argv", ["stage", "--supervised-deploy", "--revision", self.sha]),
              patch.object(STAGE, "configured_deployment_lock", return_value=("lock", 1001)) as config,
              patch.object(STAGE, "supervised_deploy") as deploy,
              patch.object(STAGE, "deployment_event") as emit):
            STAGE.main()
            self.assertEqual(len(emit.call_args_list), 1)
            emit.reset_mock()
            deploy.side_effect = fail
            with self.assertRaises(subprocess.CalledProcessError) as failed:
                STAGE.main()
            self.assertIs(failed.exception, error)
            emit.assert_called_with(f"gway_mcp_failure_v1 {attempt} {self.sha} ansible exit_2", 3)
            self.assertNotIn("private", str(emit.call_args_list))
            config.side_effect = PermissionError("private path")
            with self.assertRaises(PermissionError):
                STAGE.main()
            emit.assert_called_with(f"gway_mcp_failure_v1 {attempt} {self.sha} configuration permission", 3)
            emit.reset_mock()
            os.environ["GWAY_MCP_TRANSACTION_ATTEMPT"] = "invalid"
            with self.assertRaises(PermissionError):
                STAGE.main()
            emit.assert_not_called()

    def test_selected_journal_receipt_is_scoped_and_nonblocking(self):
        import socket
        path = str(self.root / "socket")
        attempt = "b" * 32
        line = f"gway_mcp_failure_v1 {attempt} {self.sha} publication exit_1"
        with (patch.object(STAGE, "DEPLOY_SOCKET", path),
              patch.dict(os.environ, {"GWAY_MCP_DEPLOY_EVENTS": "1", "GWAY_MCP_TRANSACTION_ATTEMPT": attempt}),
              patch.object(socket, "socket") as factory):
            client = factory.return_value.__enter__.return_value
            STAGE.deployment_event("raw\nprivate")
            STAGE.deployment_event(line, 3)
            factory.assert_called_once_with(socket.AF_UNIX, socket.SOCK_DGRAM)
            client.setblocking.assert_called_once_with(False)
            client.sendto.assert_called_once_with(
                f"PRIORITY=3\nSYSLOG_IDENTIFIER=gway-mcp-deploy\nMESSAGE={line}\n".encode(), path)
            client.sendto.side_effect = [BlockingIOError(), None]
            self.assertFalse(STAGE.deployment_event(line, 3))
            client.sendto.assert_called_with(
                f"PRIORITY=3\nSYSLOG_IDENTIFIER=gway-mcp-deploy\nMESSAGE=gway_mcp_fallback_v1 {attempt} {self.sha} publication exit_1\n".encode(),
                "/run/systemd/journal/socket")
        marker = f"gway_mcp_transaction {attempt} ansible"
        task = "Journal exact releases and guard incompatible transitions"
        rows = [f"gway_mcp_transaction {attempt} configuration", marker,
                f"gway_mcp_task_v1 {attempt} task_failed {task}", line.replace("publication", "ansible")]
        with (patch.object(STAGE, "DEPLOY_POLICY", Path(__file__)),
              patch.object(STAGE.subprocess, "run", return_value=Mock(
                  stdout="\n".join(json.dumps({"MESSAGE": line}) for line in rows))) as query):
            self.assertEqual(STAGE.inspect_supervisor()["failures"],
                             [{"task": task, "code": "task_failed"},
                              {"revision": self.sha, "phase": "ansible", "code": "exit_1"}])
            for call in query.call_args_list:
                self.assertIn("--namespace=gway-mcp-deploy", call.args[0])
                self.assertFalse(any(arg.startswith("--grep") for arg in call.args[0]))
        mixed = [json.dumps({"MESSAGE": line, "_SYSTEMD_INVOCATION_ID": str(i) * 32})
                 for i, line in enumerate(rows)]
        self.assertNotIn("failures", STAGE.selected_supervisor(mixed))
        with self.assertRaises(ValueError):
            STAGE.supervisor_evidence(rows, "c" * 32, set())

    def test_selected_journal_loss_blocks_admission_and_preserves_ansible_error(self):
        attempt = "c" * 32
        env = {"GWAY_MCP_DEPLOY_EVENTS": "1", "GWAY_MCP_TRANSACTION_ATTEMPT": attempt}
        error = subprocess.CalledProcessError(2, ["private fixture"])
        with (patch.dict(os.environ, env),
              patch("sys.argv", ["stage", "--supervised-deploy", "--revision", self.sha]),
              patch.object(STAGE, "configured_deployment_lock", return_value=("lock", 1001)) as config,
              patch.object(STAGE, "supervised_deploy") as deploy,
              patch.object(STAGE, "send_event", side_effect=FileNotFoundError()) as send):
            with self.assertRaises(RuntimeError):
                STAGE.main()
            config.assert_not_called()
            deploy.assert_not_called()
            self.assertEqual(send.call_args_list[1].args,
                             ("/run/systemd/journal/socket", f"gway_mcp_transport_v1 {attempt} configuration", 3))
            send.reset_mock()
            send.side_effect = [None, None, OSError(), None]

            def fail(*args):
                STAGE.supervisor_phase("ansible")
                raise error

            deploy.side_effect = fail
            with self.assertRaises(subprocess.CalledProcessError) as failed:
                STAGE.main()
            self.assertIs(failed.exception, error)
            send.assert_called_with("/run/systemd/journal/socket",
                                    f"gway_mcp_fallback_v1 {attempt} {self.sha} ansible exit_2", 3)
            self.assertNotIn("private", str(send.call_args_list))

    def test_supervisor_phase_only_emits_fixed_scoped_markers(self):
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with redirect_stdout(output), patch.dict(os.environ, {"GWAY_MCP_TRANSACTION_ATTEMPT": "a" * 32}):
            STAGE.supervisor_phase("cleanup")
            STAGE.supervisor_phase("private fixture output")
        with redirect_stdout(output), patch.dict(os.environ, {"GWAY_MCP_TRANSACTION_ATTEMPT": "invalid"}):
            STAGE.supervisor_phase("complete")
        self.assertEqual(output.getvalue(), "gway_mcp_transaction " + "a" * 32 + " cleanup\n")

    def guarded_switch(self, old, revision):
        token="a"*32
        # Real files and journal; simulate only the private gateway helper.
        frozen=[False]
        def call(prefix,record,operation):
            self.assertEqual(record["token"],token)
            if operation=="freeze":
                frozen[0]=True
            elif operation=="thaw":
                self.assertTrue(frozen[0])
                frozen[0]=False
            elif operation=="owner":
                return {"frozen":frozen[0]}
            else:
                self.assertTrue(frozen[0])
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",revision,token,previous=old,maintenance_transition=True)
            STAGE.transition(self.prefix,"activate",revision,token)
            STAGE.transition(self.prefix,"finish",revision,token,verified=True)
        self.assertFalse(frozen[0])
        self.assertFalse((self.prefix/STAGE.JOURNAL).exists())

    def test_profile_history_transition_requires_both_sealed_releases(self):
        from datetime import datetime, timezone, timedelta
        from gway_remote.watchtower_exec_transport import RequestLedger
        from gway_remote.watchtower_exec_update_gate import transition_all

        def commit(text):
            pkg = self.source/"gway_remote"
            (pkg/"watchtower_exec_update_gate.py").write_text(text)
            (pkg/"node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg/"watchtower_exec_transport.py").write_text("WATCHTOWER_PROFILE_LEDGER_VERSION = 2\n")
            subprocess.run(["git","-C",str(self.source),"add","."],check=True)
            subprocess.run(["git","-C",str(self.source),"-c","user.name=Test",
                "-c","user.email=test@example.invalid","commit","-qam","capability"],check=True)
            return subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()

        legacy = STAGE.stage(self.source,self.sha,self.prefix)
        v2 = commit("PROFILE_TRANSITION_CAPABILITY = 2\n")
        STAGE.stage(self.source,v2,self.prefix,stage_only=True)
        v3 = commit("PROFILE_TRANSITION_CAPABILITY = 2\n# next release\n")
        STAGE.stage(self.source,v3,self.prefix,stage_only=True)
        ledger = RequestLedger(self.root/"requests.sqlite3")
        token = "a"*32
        key = "b"*32
        ledger.reserve(request_id=key,node="gway-001",command="true",
            principal="synthetic",host_key_sha256="c"*64,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
            profile="extended")
        ledger.claim_dispatch(key,profile="extended")
        ledger.mark_dispatched(key,confirmed=True)
        ledger.record_result_state(key,"succeeded",profile="extended")
        before=ledger.get(key)
        def call(prefix,record,operation):
            return transition_all(ledger,{},operation,record["token"],
                profile_aware=STAGE.profile_transition(prefix,record))
        with patch.object(STAGE,"gate_call",side_effect=call):
            with self.assertRaisesRegex(RuntimeError,"evidence incomplete"):
                STAGE.transition(self.prefix,"begin",v2,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual((self.prefix/"current").resolve(),legacy)
            self.assertFalse(ledger.transition_owner_status(token)["frozen"])
            # Untouched preparation can be aborted; use isolated fixture pointers
            # to model a pre-profile baseline already at v2.
            (self.prefix/STAGE.JOURNAL).unlink()
            STAGE.switch_pointer(self.prefix,v2)
            STAGE.transition(self.prefix,"begin",v3,token,previous=v2,maintenance_transition=True)
            STAGE.transition(self.prefix,"activate",v3,token)
            STAGE.transition(self.prefix,"rollback",v2,token)
            STAGE.transition(self.prefix,"finish",v2,token,verified=True)
            self.assertFalse(ledger.transition_owner_status(token)["frozen"])
            self.assertEqual(ledger.get(key),before)
            self.assertEqual(ledger.profile_binding(key),{"profile":"extended","seconds":900})
            self.assertFalse(ledger.claim_dispatch(key,profile="extended"))
            self.assertEqual(STAGE.current_revision(self.prefix),v2)
            self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_unit_backup_survives_controller_loss_and_wrong_process_blocks_thaw(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        originals={}
        for name in STAGE.UNIT_MODULES:
            originals[name]=("[Service]\n# "+name+"\n").encode()
            (unit_root/name).write_bytes(originals[name])
            (unit_root/name).chmod(0o644)
        token="a"*32
        frozen=[False]
        def call(prefix,record,operation):
            if operation=="freeze":
                frozen[0]=True
            elif operation=="owner":
                return {"frozen":frozen[0]}
            elif operation=="thaw":
                frozen[0]=False
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            for name in originals:
                (unit_root/name).write_bytes(b"changed")
            STAGE.transition(self.prefix,"rollback",self.sha,token,unit_root=unit_root)
            self.assertEqual({n:(unit_root/n).read_bytes() for n in originals},originals)
            # Wrong runtime unit bytes cannot be certified even with the
            # caller's attestation. The durable snapshot remains.
            with self.assertRaises((OSError,RuntimeError)):
                STAGE.transition(self.prefix,"finish",self.sha,token,verified=True,unit_root=unit_root)
            self.assertTrue(frozen[0])
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"frozen")

    def test_service_launcher_reexec_pins_immutable_process_argv(self):
        # Run the tiny synthetic module, not an installed service.
        module=self.source/"gway_remote/mcp_bearer_gateway.py"
        module.write_text("from pathlib import Path\nif __name__=='__main__':\n print(Path('/proc/self/cmdline').read_bytes().split(bytes(1))[2].decode())\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","pinned argv"],check=True)
        rev=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        release=STAGE.stage(self.source,rev,self.prefix)
        output=subprocess.check_output(["/usr/bin/python3","-I",str(self.prefix/"current/run.py"),
                                        "mcp_bearer_gateway"],text=True,timeout=5)
        self.assertEqual(output.strip(),str(release/"run.py"))

    def test_process_revision_checks_real_proc_identity(self):
        import select
        from types import SimpleNamespace
        for module in STAGE.UNIT_MODULES.values():
            (self.source/"gway_remote"/(module+".py")).write_text(
                "import time\nif __name__=='__main__':\n print('ready',flush=True)\n time.sleep(6)\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","live fixture"],check=True)
        rev=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        STAGE.stage(self.source,rev,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        children={}
        try:
            for name,module in STAGE.UNIT_MODULES.items():
                (unit_root/name).write_text("[Service]\n")
                (unit_root/name).chmod(0o644)
                child=subprocess.Popen(["/usr/bin/python3","-I",str(self.prefix/"current/run.py"),
                                       module,"synthetic"],stdout=subprocess.PIPE,text=True)
                children[name]=child
                self.assertTrue(select.select([child.stdout],[],[],3)[0])
                self.assertEqual(child.stdout.readline().strip(),"ready")
            def show(argv,**kwargs):
                self.assertEqual(argv[:2],["/usr/bin/systemctl","show"])
                name=argv[2]
                return SimpleNamespace(stdout="MainPID="+str(children[name].pid)+
                    "\nActiveState=active\nFragmentPath="+str(unit_root/name)+"\n")
            # systemd and account lookups are synthetic; /proc PID, executable,
            # argv, starttime and actual immutable reexec are not mocked.
            with patch.object(STAGE.subprocess,"run",side_effect=show), \
                 patch("pwd.getpwnam",return_value=SimpleNamespace(pw_uid=os.geteuid())):
                STAGE.verify_processes(self.prefix,rev,unit_root)
                with self.assertRaisesRegex(RuntimeError,"revision not proven"):
                    STAGE.verify_processes(self.prefix,"f"*40,unit_root)
        finally:
            for child in children.values():
                child.terminate()
                child.wait(timeout=3)
                child.stdout.close()

    def supervised_pair(self, phase):
        original, candidate = self.staged_pair()
        units = self.root / "units"
        units.mkdir()
        for name in STAGE.UNIT_MODULES:
            (units / name).write_text("[Service]\\n")
            (units / name).chmod(0o644)
        record = dict(token="a" * 32, previous=original.name, target=candidate.name,
                      supervised=True, selected=original.name, phase=phase,
                      units=STAGE.snapshot_units(units), auxiliary=[],
                      digests={p.name: STAGE.verify_release(self.prefix, p.name)
                               for p in (original, candidate)})
        STAGE.write_journal(self.prefix, record)
        return units, record, original, candidate

    def test_prepared_recovery_rechecks_helper_before_thaw(self):
        units, record, original, candidate = self.supervised_pair("prepared")
        extra = candidate / "unexpected.pyc"
        with patch.object(STAGE, "verify_processes"), patch.object(
                STAGE, "verify_watchtower_http", side_effect=lambda: extra.write_bytes(b"x")), patch.object(
                STAGE, "gate_call", return_value={"frozen": True, "auxiliary": [], "thawed": True}) as gate:
            with self.assertRaisesRegex(ValueError, "bytecode=1"):
                STAGE.recover_prepared(self.prefix, candidate.name, record["token"], units)
        gate.assert_not_called()
        self.assertEqual(STAGE.read_journal(self.prefix), record)
        self.assertTrue(extra.exists())

    def test_supervised_finish_rechecks_original_after_health_before_verification(self):
        units, record, original, candidate = self.supervised_pair("frozen")
        manifest = original / "manifest.json"
        before = manifest.read_bytes()
        with patch.object(STAGE, "verify_processes"), patch.object(
                STAGE, "verify_watchtower_http", side_effect=lambda: manifest.write_bytes(before + b" ")), patch.object(
                STAGE, "gate_ready", return_value=True), patch.object(STAGE, "gate_call") as gate:
            with self.assertRaisesRegex(RuntimeError, "runtime manifest changed"):
                STAGE.transition(self.prefix, "finish", original.name, record["token"],
                                 verified=True, unit_root=units)
        gate.assert_not_called()
        self.assertEqual(STAGE.read_journal(self.prefix), record)

    def test_forward_compatible_marker_requires_archived_verified_transition(self):
        self.check_forward_marker(interrupt=False)

    def test_interrupted_forward_archive_and_verified_retry_emit_no_marker(self):
        self.check_forward_marker(interrupt=True)

    def check_forward_marker(self, *, interrupt):
        from contextlib import redirect_stdout
        from io import StringIO

        (self.source / "gway_remote/__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 2\n")
        units = self.source / "deploy/mcp-bearer"
        for name in STAGE.UNIT_MODULES:
            (units / name).write_text("[Service]\n")
            (units / name).chmod(0o644)
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qm", "compatible"], check=True)
        self.sha = subprocess.check_output(
            ["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        original, candidate = self.staged_pair()
        token = "c" * 32
        owner = {"frozen": False, "auxiliary": ["coordination"]}
        with patch.object(STAGE, "gate_call", return_value=owner) as gate, patch.object(
                STAGE, "verify_processes"), patch.object(STAGE, "verify_watchtower_http"):
            STAGE.transition(self.prefix, "begin", candidate.name, token, previous=original.name,
                             supervised=True, unit_root=units)
            STAGE.transition(self.prefix, "activate", candidate.name, token, unit_root=units)
            with redirect_stdout(StringIO()) as output:
                if interrupt:
                    with patch.object(STAGE, "archive_preparation", side_effect=OSError("interrupted")):
                        with self.assertRaises(OSError):
                            STAGE.transition(self.prefix, "finish", candidate.name, token,
                                             verified=True, unit_root=units)
                    self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "verified")
                STAGE.transition(self.prefix, "finish", candidate.name, token, verified=True, unit_root=units)
            expected = "" if interrupt else f"compatible_archived {original.name} {candidate.name}\n"
            self.assertEqual(output.getvalue(), expected)
            self.assertEqual({call.args[2] for call in gate.call_args_list}, {"owner"})
            self.assertIsNone(STAGE.read_journal(self.prefix))
            receipt, = (self.prefix / ".runtime-transition-receipts").glob("*.json")
            self.assertEqual(json.loads(receipt.read_text())["selected"], candidate.name)

    def test_rollback_and_verified_retry_do_not_report_forward_compatibility(self):
        units, record, original, candidate = self.supervised_pair("compatible")
        owner = {"frozen": False, "auxiliary": []}
        with patch.object(STAGE, "compatible_transition", return_value=True), patch.object(
                STAGE, "verify_processes"), patch.object(STAGE, "verify_watchtower_http"), patch.object(
                STAGE, "gate_call", return_value=owner), patch("builtins.print") as output:
            with patch.object(STAGE, "archive_preparation", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    STAGE.transition(self.prefix, "finish", original.name, record["token"],
                                     verified=True, unit_root=units)
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "verified")
            STAGE.transition(self.prefix, "finish", original.name, record["token"],
                             verified=True, unit_root=units)
            output.assert_not_called()

    def test_compatible_recovery_archives_proven_original_without_restart(self):
        units, record, original, _ = self.supervised_pair("compatible")
        journal = self.prefix / STAGE.JOURNAL
        raw = journal.read_bytes()
        import hashlib
        correlation = hashlib.sha256(record["token"].encode()).hexdigest()
        owner = {"frozen": False, "auxiliary": []}
        with (patch.object(STAGE, "compatible_transition", return_value=True),
              patch.object(STAGE, "verify_processes"),
              patch.object(STAGE, "verify_watchtower_http", side_effect=[RuntimeError("unhealthy"), None]),
              patch.object(STAGE, "gate_call", return_value=owner) as gate,
              patch.object(STAGE, "switch_pointer") as switch,
              patch.object(STAGE.subprocess, "run") as systemd):
            with self.assertRaisesRegex(RuntimeError, "no longer matches"):
                STAGE.reconcile_watchtower(self.prefix, units, original_correlation="f" * 64)
            self.assertEqual(journal.read_bytes(), raw)
            with self.assertRaisesRegex(RuntimeError, "unhealthy"):
                STAGE.reconcile_watchtower(self.prefix, units, original_correlation=correlation)
            self.assertEqual(journal.read_bytes(), raw)
            self.assertTrue(STAGE.reconcile_watchtower(self.prefix, units, original_correlation=correlation))
            self.assertFalse(STAGE.reconcile_watchtower(self.prefix, units, original_correlation=correlation))
            switch.assert_not_called()
            systemd.assert_not_called()
            self.assertEqual({call.args[2] for call in gate.call_args_list}, {"owner"})
        self.assertEqual(STAGE.current_revision(self.prefix), original.name)
        before, = (self.prefix / ".runtime-recovery-receipts").glob("*.json")
        self.assertEqual(before.read_bytes(), raw)
        after, = (self.prefix / ".runtime-transition-receipts").glob("*.json")
        self.assertEqual(json.loads(after.read_text())["selected"], original.name)

    def test_compatible_finish_rejects_pointer_change_without_fencing(self):
        units, record, original, candidate = self.supervised_pair("compatible")
        owner = {"frozen": False, "auxiliary": []}
        with patch.object(STAGE, "compatible_transition", return_value=True), patch.object(
                STAGE, "verify_processes"), patch.object(
                STAGE, "verify_watchtower_http", side_effect=lambda: STAGE.switch_pointer(
                    self.prefix, candidate.name)), patch.object(STAGE, "gate_call", return_value=owner) as gate:
            with self.assertRaisesRegex(RuntimeError, "selection changed"):
                STAGE.transition(self.prefix, "finish", original.name, record["token"],
                                 verified=True, unit_root=units)
        self.assertEqual([call.args[2] for call in gate.call_args_list], ["owner"])
        self.assertEqual(STAGE.read_journal(self.prefix), record)

    def test_verified_recovery_drift_never_restarts_or_thaws(self):
        units, record, original, candidate = self.supervised_pair("verified")
        with patch.object(STAGE, "verify_processes"), patch.object(
                STAGE, "verify_watchtower_http", side_effect=lambda: (original / "run.py").unlink()), patch.object(
                STAGE, "gate_call") as gate, patch.object(STAGE.subprocess, "run") as service:
            with self.assertRaisesRegex(ValueError, "missing=1"):
                STAGE.reconcile_watchtower(self.prefix, units)
        gate.assert_not_called()
        service.assert_not_called()
        self.assertEqual(STAGE.read_journal(self.prefix), record)

    def test_operator_postcheck_rejects_pending_or_changed_selection(self):
        original, candidate = self.staged_pair()
        with patch.object(STAGE, "WATCHTOWER_RELEASE_UID", os.geteuid()):
            check = STAGE.watchtower_release_digest
            self.assertEqual(check(self.prefix, original.name), STAGE.verify_release(self.prefix, original.name))
            with self.assertRaisesRegex(RuntimeError, "selection changed"):
                check(self.prefix, candidate.name)
            (self.prefix / STAGE.JOURNAL).symlink_to("missing")
            with self.assertRaisesRegex(RuntimeError, "pending"):
                check(self.prefix, original.name)

    def test_operator_postcheck_rejects_ambiguous_manifest_without_disclosing_fields(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        manifest = release / "manifest.json"
        raw = manifest.read_bytes()
        # Each last value is correct. A last-key-wins decoder accepts these.
        cases = [
            b'{"revision":"private-value",' + raw[1:],
            b'{"sha256":{},' + raw[1:],
            raw.replace(b'"run.py":', b'"run.py":"private-value","run.py":', 1),
            b'{"private-field":',
            b'\xff',
            b'[' * 2000,
        ]
        with patch.object(STAGE, "WATCHTOWER_RELEASE_UID", os.geteuid()):
            for index, payload in enumerate(cases):
                with self.subTest(index=index):
                    self.assertNotEqual(payload, raw)
                    manifest.write_bytes(payload)
                    with self.assertRaisesRegex(ValueError, "^immutable release manifest invalid$"):
                        STAGE.watchtower_release_digest(self.prefix, self.sha)
                    self.assertEqual(manifest.read_bytes(), payload)
            manifest.unlink()
            with self.assertRaisesRegex(ValueError, "^immutable release manifest missing$"):
                STAGE.watchtower_release_digest(self.prefix, self.sha)
            self.assertFalse(manifest.exists())

    def test_missing_manifest_blocks_prepared_recovery_before_thaw(self):
        units, record, original, candidate = self.supervised_pair("prepared")
        (candidate / "manifest.json").unlink()
        with patch.object(STAGE, "gate_call") as gate, patch.object(STAGE.subprocess, "run") as service:
            with self.assertRaisesRegex(ValueError, "manifest missing"):
                STAGE.recover_prepared(self.prefix, candidate.name, record["token"], units)
        gate.assert_not_called()
        service.assert_not_called()
        self.assertEqual(STAGE.read_journal(self.prefix), record)
        self.assertEqual((self.prefix / "current").resolve(), original)

    def test_operator_postcheck_does_not_accept_arbitrary_owner(self):
        STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual(STAGE.WATCHTOWER_RELEASE_UID, 0)
        with patch.object(STAGE, "WATCHTOWER_RELEASE_UID", os.geteuid() + 1):
            with self.assertRaises(PermissionError):
                STAGE.watchtower_release_digest(self.prefix, self.sha)

    def test_follow_on_shell_checks_seal_before_success(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        scripts = self.source / "scripts"
        scripts.mkdir()
        # Substitute the disposable owner only in a private copy.
        helper = (ROOT / "scripts/stage-mcp-runtime.py").read_text()
        (scripts / "stage-mcp-runtime.py").write_text(helper.replace(
            "WATCHTOWER_RELEASE_UID = 0", "WATCHTOWER_RELEASE_UID = os.geteuid()"))
        shell = (ROOT / "scripts/watchtower-auto-deploy.sh").read_text()
        start = shell.index("watchtower_release_digest()")
        end = shell.index("watchtower_notice deploy-activated", start)
        final = shell.index("final_digest=", end)
        self.assertLess(end, shell.index("watchtower-enrollment-refresh.yml"))
        self.assertLess(shell.index("watchtower-abb-csms-read.yml"), final)
        fragment = shell[start:end].replace("/opt/gway-mcp", str(self.prefix))
        fragment += '"$@"\n' + shell[final:shell.index("watchtower_notice deploy-verified", final)]

        def run(*command):
            return subprocess.run(["sh", "-eu", "-c", fragment, "fixture", *command],
                                  env={"tmp": str(self.root), "sha": self.sha, "PATH": "/usr/bin:/bin"},
                                  capture_output=True, text=True, timeout=10)

        result = run("true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "watchtower_manifest_verified=" + self.sha)
        result = run("sh", "-c", 'echo >> "$1"', "fixture", str(release / "manifest.json"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manifest changed", result.stderr)
        extra = release / "private-name.pyc"
        result = run("touch", str(extra))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(extra.name, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertTrue(extra.exists())

    def test_launcher_imports_leave_exact_file_set_even_on_failure(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        digest = STAGE.verify_release(self.prefix, self.sha)
        for command in ("--check", "mcp_http", "cli"):
            with self.subTest(command=command):
                result = subprocess.run(["/usr/bin/python3", "-I", str(release / "run.py"), command],
                                        capture_output=True, timeout=15)
                if command == "cli":
                    # This fixture deliberately has no CLI module.
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(b"gway_remote.__main__", result.stderr)
                else:
                    self.assertEqual(result.returncode, 0)
                self.assertEqual(STAGE.verify_release(self.prefix, self.sha), digest)

    def staged_pair(self):
        original = STAGE.stage(self.source, self.sha, self.prefix)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "--allow-empty",
                        "-qm", "candidate"], check=True)
        target = subprocess.check_output(
            ["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        return original, STAGE.stage(self.source, target, self.prefix, stage_only=True)

    def converge_fixture(self, target, verify):
        with patch.object(STAGE, "stop_local"), patch.object(
                STAGE, "local_service", return_value={"ActiveState": "active", "MainPID": "123",
                                                      "ControlPID": "0"}), patch.object(
                STAGE, "verify_local", side_effect=verify):
            STAGE.local_converge(self.prefix, target)

    def interrupted_local_start(self):
        original, candidate = self.staged_pair()
        # Simulate process loss after the pointer switch and successful start.
        with self.assertRaises(KeyboardInterrupt):
            self.converge_fixture(candidate.name, KeyboardInterrupt())
        self.assertEqual((self.prefix / "current").resolve(), candidate)
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "prepared")
        return original, candidate

    def test_local_resume_verifies_running_candidate_without_second_outage(self):
        original, candidate = self.interrupted_local_start()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local", return_value=active) as verify, patch.object(STAGE, "switch_pointer") as switch:
            STAGE.local_converge(self.prefix, candidate.name)
            verify.assert_called_once_with(self.prefix, candidate.name)
            self.assertEqual((self.prefix / "previous").resolve(), original)
            self.assertIsNone(STAGE.read_journal(self.prefix))
            STAGE.local_converge(self.prefix, candidate.name)
            self.assertEqual(verify.call_count, 2)
            switch.assert_not_called()
            self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))

    def test_local_resume_keeps_evidence_when_active_proof_fails(self):
        original, candidate = self.interrupted_local_start()
        journal = (self.prefix / STAGE.JOURNAL).read_bytes()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        for failure in ("health", "candidate", "previous"):
            manifest = (original if failure == "previous" else candidate) / "manifest.json"
            raw = manifest.read_bytes()

            def verify(prefix, revision):
                if failure == "health":
                    raise RuntimeError("health unavailable")
                manifest.write_bytes(raw + b" ")

            with self.subTest(failure=failure), patch.object(
                    STAGE, "local_service", return_value=active) as service, patch.object(
                    STAGE, "verify_local", side_effect=verify):
                with self.assertRaisesRegex(RuntimeError, "health unavailable|manifest changed"):
                    STAGE.local_converge(self.prefix, candidate.name)
                self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))
                self.assertEqual((self.prefix / STAGE.JOURNAL).read_bytes(), journal)
                self.assertEqual((self.prefix / "current").resolve(), candidate)
            manifest.write_bytes(raw)

    def test_local_resume_requires_stable_service_before_cleanup(self):
        _, candidate = self.interrupted_local_start()
        journal = (self.prefix / STAGE.JOURNAL).read_bytes()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        for states in ([dict(active, ControlPID="42")], [dict(active, ActiveState="activating")],
                       [dict(active, ActiveState="inactive")], [active, dict(active, MainPID="456")]):
            with self.subTest(states=states), patch.object(
                    STAGE, "local_service", side_effect=states) as service, patch.object(STAGE, "verify_local"):
                with self.assertRaisesRegex(RuntimeError, "local activation"):
                    STAGE.local_converge(self.prefix, candidate.name)
                self.assertEqual((self.prefix / STAGE.JOURNAL).read_bytes(), journal)
                self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))

    def test_local_resume_stopped_candidate_uses_normal_activation(self):
        original, candidate = self.interrupted_local_start()
        inactive = {"ActiveState": "inactive", "MainPID": "0", "ControlPID": "0"}
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        states = [inactive, None, inactive, None, active, active]
        with patch.object(STAGE, "local_service", side_effect=states) as service, patch.object(
                STAGE, "verify_local") as verify:
            STAGE.local_converge(self.prefix, candidate.name)
            verify.assert_called_once_with(self.prefix, candidate.name)
            self.assertEqual([c.args[0] for c in service.call_args_list], ["show", "stop", "show", "start", "show", "show"])
            self.assertEqual((self.prefix / "previous").resolve(), original)
            self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_initial_activation_checks_ownership_before_stop(self):
        original, candidate = self.staged_pair()
        check = STAGE.require_local_release

        def replace_journal(prefix, revision, digest):
            check(prefix, revision, digest)
            record = STAGE.read_journal(prefix)
            STAGE.write_journal(prefix, dict(record, token="f" * 32))

        with patch.object(STAGE, "require_local_release", side_effect=replace_journal), patch.object(
                STAGE, "local_service", return_value={"ActiveState": "active"}), patch.object(
                STAGE, "stop_local") as stop:
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            stop.assert_not_called()
        self.assertEqual(STAGE.current_revision(self.prefix), original.name)
        self.assertEqual(STAGE.read_journal(self.prefix)["token"], "f" * 32)

    def test_initial_activation_rechecks_selection_after_health(self):
        original, candidate = self.staged_pair()

        def verify(prefix, revision):
            STAGE.switch_pointer(prefix, original.name)

        with self.assertRaisesRegex(RuntimeError, "local activation changed"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "prepared")
        self.assertEqual(STAGE.current_revision(self.prefix), original.name)
        self.assertFalse((self.prefix / "previous").is_symlink())

    def test_initial_activation_stops_on_replaced_journal_during_stop(self):
        original, candidate = self.staged_pair()

        def stop():
            record = STAGE.read_journal(self.prefix)
            STAGE.write_journal(self.prefix, dict(record, token="d" * 32))

        with patch.object(STAGE, "stop_local", side_effect=stop) as stopped, patch.object(
                STAGE, "local_service", return_value={"ActiveState": "active"}) as service:
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            stopped.assert_called_once_with()
            service.assert_called_once_with("show")
        self.assertEqual(STAGE.current_revision(self.prefix), original.name)
        self.assertEqual(STAGE.read_journal(self.prefix)["token"], "d" * 32)

    def test_initial_activation_stops_on_replaced_rollback_during_stop(self):
        _, candidate = self.staged_pair()

        def stop():
            record = STAGE.read_journal(self.prefix, local=True)
            if record["phase"] == "local_rollback":
                STAGE.write_journal(self.prefix, dict(record, token="e" * 32))

        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "stop_local", side_effect=stop), patch.object(
                STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local", side_effect=RuntimeError("candidate unhealthy")):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            self.assertEqual([c.args[0] for c in service.call_args_list].count("start"), 1)
        self.assertEqual(STAGE.current_revision(self.prefix), candidate.name)
        self.assertEqual(STAGE.read_journal(self.prefix, local=True)["token"], "e" * 32)

    def test_initial_activation_preserves_replaced_journal(self):
        _, candidate = self.staged_pair()

        def verify(prefix, revision):
            record = STAGE.read_journal(prefix)
            STAGE.write_journal(prefix, dict(record, token="b" * 32))

        with self.assertRaisesRegex(RuntimeError, "local activation changed"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual(STAGE.read_journal(self.prefix)["token"], "b" * 32)
        self.assertFalse((self.prefix / "previous").is_symlink())

    def test_initial_activation_failed_probe_cannot_overwrite_another_transition(self):
        _, candidate = self.staged_pair()

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                record = STAGE.read_journal(prefix)
                STAGE.write_journal(prefix, dict(record, token="c" * 32))
                raise RuntimeError("candidate unhealthy")

        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "stop_local") as stop, patch.object(
                STAGE, "local_service", return_value=active), patch.object(
                STAGE, "verify_local", side_effect=verify):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            stop.assert_called_once_with()
        self.assertEqual(STAGE.read_journal(self.prefix)["token"], "c" * 32)
        self.assertEqual(STAGE.current_revision(self.prefix), candidate.name)

    def test_initial_activation_rechecks_previous_manifest(self):
        original, candidate = self.staged_pair()

        def verify(prefix, revision):
            manifest = original / "manifest.json"
            manifest.write_bytes(manifest.read_bytes() + b" ")

        with self.assertRaisesRegex(RuntimeError, "local release manifest changed"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "prepared")
        self.assertEqual(STAGE.current_revision(self.prefix), candidate.name)
        self.assertFalse((self.prefix / "previous").is_symlink())

    def test_initial_activation_requires_stable_pid(self):
        _, candidate = self.staged_pair()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}

        def verify(prefix, revision):
            active["MainPID"] = "456"

        with patch.object(STAGE, "stop_local") as stop, patch.object(
                STAGE, "local_service", side_effect=lambda action: active.copy()), patch.object(
                STAGE, "verify_local", side_effect=verify):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            stop.assert_called_once_with()
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "prepared")
        self.assertFalse((self.prefix / "previous").is_symlink())

    def test_local_candidate_bytecode_after_start_restores_verified_original(self):
        original, candidate = self.staged_pair()
        extra = candidate / "private-name.pyc"

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                extra.write_bytes(b"unexpected")

        with self.assertRaisesRegex(ValueError, "extra=1 missing=0 bytecode=1") as failure:
            self.converge_fixture(candidate.name, verify)
        self.assertNotIn(extra.name, str(failure.exception))
        self.assertTrue(extra.exists())
        self.assertEqual((self.prefix / "current").resolve(), original)
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def interrupted_local_rollback(self):
        original, candidate = self.staged_pair()

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                raise RuntimeError("candidate unhealthy")
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual((self.prefix / "current").resolve(), original)
        return original, candidate

    def test_local_rollback_write_failure_stops_before_compensation(self):
        _, candidate = self.staged_pair()
        write = STAGE.write_journal

        def record_phase(prefix, record):
            if record["phase"] == "local_rollback":
                raise OSError("journal unavailable")
            write(prefix, record)

        with patch.object(STAGE, "write_journal", side_effect=record_phase), patch.object(
                STAGE, "stop_local") as stop, patch.object(
                STAGE, "local_service", return_value={"ActiveState": "active"}), patch.object(
                STAGE, "verify_local", side_effect=RuntimeError("unhealthy")):
            with self.assertRaisesRegex(OSError, "journal unavailable"):
                STAGE.local_converge(self.prefix, candidate.name)
            stop.assert_called_once_with()
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"], "prepared")
        self.assertEqual((self.prefix / "current").resolve(), candidate)

    def test_local_rollback_resume_never_reactivates_failed_candidate(self):
        original, candidate = self.interrupted_local_rollback()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local") as verify, patch.object(STAGE, "switch_pointer") as switch:
            with self.assertRaisesRegex(RuntimeError, "rollback verified"):
                STAGE.local_converge(self.prefix, candidate.name)
            verify.assert_called_once_with(self.prefix, original.name)
            self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))
            switch.assert_not_called()
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual((self.prefix / "current").resolve(), original)

    def test_local_rollback_interrupted_before_pointer_restore(self):
        original, candidate = self.staged_pair()
        with patch.object(STAGE, "stop_local", side_effect=[None, KeyboardInterrupt()]), patch.object(
                STAGE, "local_service", return_value={"ActiveState": "active"}), patch.object(
                STAGE, "verify_local", side_effect=RuntimeError("unhealthy")):
            with self.assertRaises(KeyboardInterrupt):
                STAGE.local_converge(self.prefix, candidate.name)
        self.assertEqual((self.prefix / "current").resolve(), candidate)
        journal = (self.prefix / STAGE.JOURNAL).read_bytes()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local") as verify:
            with self.assertRaisesRegex(RuntimeError, "ambiguous local rollback"):
                STAGE.local_converge(self.prefix, candidate.name)
            verify.assert_not_called()
            self.assertEqual((self.prefix / STAGE.JOURNAL).read_bytes(), journal)
            self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))
        inactive = {"ActiveState": "inactive", "ControlPID": "0", "MainPID": "0"}
        with patch.object(STAGE, "local_service", side_effect=[inactive, None, active, active]) as service, patch.object(
                STAGE, "verify_local") as verify:
            with self.assertRaisesRegex(RuntimeError, "rollback verified"):
                STAGE.local_converge(self.prefix, candidate.name)
            self.assertEqual([c.args[0] for c in service.call_args_list], ["show", "start", "show", "show"])
            verify.assert_called_once_with(self.prefix, original.name)
        self.assertEqual((self.prefix / "current").resolve(), original)
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_local_rollback_resume_requires_original_health_and_stable_evidence(self):
        original, candidate = self.interrupted_local_rollback()
        journal = (self.prefix / STAGE.JOURNAL).read_bytes()
        with self.assertRaisesRegex(ValueError, "invalid runtime transition journal"):
            STAGE.read_journal(self.prefix)
        with patch.object(STAGE, "local_service") as service:
            with self.assertRaisesRegex(RuntimeError, "different local transition"):
                STAGE.local_converge(self.prefix, original.name)
            service.assert_not_called()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        for fault in ("health", "digest", "pid", "control"):
            manifest = original / "manifest.json"
            raw = manifest.read_bytes()

            def verify(prefix, revision):
                if fault == "health":
                    raise RuntimeError("health unavailable")
                if fault == "digest":
                    manifest.write_bytes(raw + b" ")

            final = dict(active)
            if fault == "pid":
                final["MainPID"] = "456"
            if fault == "control":
                final["ControlPID"] = "456"
            with self.subTest(fault=fault), patch.object(
                    STAGE, "local_service", side_effect=[active, final]) as service, patch.object(
                    STAGE, "verify_local", side_effect=verify):
                with self.assertRaisesRegex(RuntimeError, "health unavailable|manifest changed|rollback changed"):
                    STAGE.local_converge(self.prefix, candidate.name)
                self.assertTrue(all(c.args == ("show",) for c in service.call_args_list))
                self.assertEqual((self.prefix / STAGE.JOURNAL).read_bytes(), journal)
                self.assertEqual((self.prefix / "current").resolve(), original)
            manifest.write_bytes(raw)

    def test_immediate_rollback_preserves_changed_journal(self):
        original, candidate = self.staged_pair()
        journal = self.prefix / STAGE.JOURNAL

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                raise RuntimeError("candidate unhealthy")
            self.assertEqual(revision, original.name)
            self.assertTrue(kwargs["legacy"])
            record = STAGE.read_journal(prefix, local=True)
            STAGE.write_journal(prefix, dict(record, token="a" * 32))

        with self.assertRaisesRegex(RuntimeError, "rollback changed"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual(json.loads(journal.read_bytes())["token"], "a" * 32)

    def test_immediate_rollback_requires_stable_service(self):
        original, candidate = self.staged_pair()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                raise RuntimeError("candidate unhealthy")
            self.assertEqual(revision, original.name)
            active["MainPID"] = "456"

        with patch.object(STAGE, "stop_local"), patch.object(
                STAGE, "local_service", side_effect=lambda action: active.copy()), patch.object(
                STAGE, "verify_local", side_effect=verify):
            with self.assertRaisesRegex(RuntimeError, "rollback changed"):
                STAGE.local_converge(self.prefix, candidate.name)
        self.assertEqual(STAGE.read_journal(self.prefix, local=True)["phase"], "local_rollback")

    def test_local_rollback_rejects_previous_drift_before_switch(self):
        original, candidate = self.staged_pair()

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                (original / "run.py").write_text("changed")
                raise RuntimeError("candidate failed")

        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual((self.prefix / "current").resolve(), candidate)
        self.assertEqual(STAGE.read_journal(self.prefix, local=True)["phase"], "local_rollback")

    def test_local_rollback_rechecks_journal_digest_after_start(self):
        original, candidate = self.staged_pair()

        def verify(prefix, revision, **kwargs):
            if revision == candidate.name:
                raise RuntimeError("candidate failed")
            manifest = original / "manifest.json"
            manifest.write_bytes(manifest.read_bytes() + b" ")

        with self.assertRaisesRegex(RuntimeError, "local release manifest changed"):
            self.converge_fixture(candidate.name, verify)
        self.assertEqual((self.prefix / "current").resolve(), original)
        self.assertEqual(STAGE.read_journal(self.prefix, local=True)["phase"], "local_rollback")

    def test_local_repeat_rejects_selection_change_during_final_digest(self):
        original, candidate = self.staged_pair()
        check = STAGE.require_local_release
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}

        def change_selection(prefix, revision, digest):
            check(prefix, revision, digest)
            STAGE.switch_pointer(prefix, candidate.name)

        with patch.object(STAGE, "require_local_release", side_effect=change_selection), patch.object(
                STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local", return_value=active):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, original.name)
            service.assert_called_once_with("show")
        self.assertEqual(STAGE.current_revision(self.prefix), candidate.name)
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_local_repeat_preserves_new_journal(self):
        _, candidate = self.interrupted_local_start()
        journal = self.prefix / STAGE.JOURNAL
        raw = journal.read_bytes()
        journal.unlink()
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}

        def verify(prefix, revision, *, legacy):
            self.assertTrue(legacy)
            STAGE.write_journal(prefix, json.loads(raw))
            return active

        with patch.object(STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local", side_effect=verify):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, candidate.name)
            service.assert_called_once_with("show")
        self.assertEqual(journal.read_bytes(), raw)
        self.assertEqual(STAGE.current_revision(self.prefix), candidate.name)
        self.assertFalse((self.prefix / "previous").is_symlink())

    def test_local_repeat_rejects_service_drift_without_restart(self):
        STAGE.stage(self.source, self.sha, self.prefix)
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        for change in ({"MainPID": "456"}, {"ControlPID": "77"}, {"ActiveState": "deactivating"}):
            with self.subTest(change=change), patch.object(
                    STAGE, "local_service", return_value=dict(active, **change)) as service, patch.object(
                    STAGE, "verify_local", return_value=active):
                with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                    STAGE.local_converge(self.prefix, self.sha)
                service.assert_called_once_with("show")
                self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_local_repeat_rejects_initial_control_process_even_if_later_idle(self):
        STAGE.stage(self.source, self.sha, self.prefix)
        active = {"ActiveState": "active", "MainPID": "123", "ControlPID": "0"}
        with patch.object(STAGE, "local_service", return_value=active) as service, patch.object(
                STAGE, "verify_local", return_value=dict(active, ControlPID="77")):
            with self.assertRaisesRegex(RuntimeError, "local activation changed"):
                STAGE.local_converge(self.prefix, self.sha)
            service.assert_called_once_with("show")
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_local_repeat_rechecks_files_without_restart(self):
        original = STAGE.stage(self.source, self.sha, self.prefix)

        def verify(prefix, revision, **kwargs):
            (original / "run.py").unlink()

        with patch.object(STAGE, "local_service") as service, patch.object(
                STAGE, "verify_local", side_effect=verify):
            with self.assertRaisesRegex(ValueError, "extra=0 missing=1 bytecode=0"):
                STAGE.local_converge(self.prefix, self.sha)
        service.assert_not_called()

    def test_local_convergence_preserves_immutable_releases_and_rollback(self):
        original = STAGE.stage(self.source, self.sha, self.prefix)
        (self.source / "gway_remote/mcp_http.py").write_text("print('candidate')\n")
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qam", "candidate"], check=True)
        target = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        candidate = STAGE.stage(self.source, target, self.prefix, stage_only=True)
        actions = []
        def service(action):
            actions.append(action)
            if action == "show":
                inactive = actions[-2:-1] == ["stop"]
                return {"ActiveState": "inactive" if inactive else "active",
                        "MainPID": "0" if inactive else "123", "ControlPID": "0"}
        def verify(prefix, rev, *, legacy=False):
            self.assertEqual(STAGE.current_revision(prefix), rev)
            if rev == target:
                raise RuntimeError("candidate unhealthy")
        with patch.object(STAGE, "local_service", side_effect=service), \
             patch.object(STAGE, "verify_local", side_effect=verify), \
             patch.object(STAGE, "gate_call", side_effect=AssertionError("not a gateway")):
            with self.assertRaisesRegex(RuntimeError, "candidate unhealthy"):
                STAGE.local_converge(self.prefix, target)
        self.assertEqual((self.prefix / "current").resolve(), original)
        self.assertTrue(candidate.exists())
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(actions.count("stop"), 2)
        with patch.object(STAGE, "local_service", side_effect=service), \
             patch.object(STAGE, "verify_local"):
            STAGE.local_converge(self.prefix, target)
        self.assertEqual((self.prefix / "current").resolve(), candidate)
        self.assertEqual((self.prefix / "previous").resolve(), original)
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_abort_prepared_requires_exact_unfrozen_original(self):
        STAGE.stage(self.source, self.sha, self.prefix)
        token = "a" * 32
        unit_root = self.root / "units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root / name).write_text("[Service]\n")
            (unit_root / name).chmod(0o644)
        def call(prefix, record, op):
            if op == "freeze":
                raise RuntimeError("blocked by legacy claims")
            return {"frozen": False, "auxiliary": []}
        with patch.object(STAGE, "gate_call", side_effect=call):
            with self.assertRaisesRegex(RuntimeError, "blocked"):
                STAGE.transition(self.prefix, "begin", self.sha, token, previous=self.sha, unit_root=unit_root,maintenance_transition=True)
            with self.assertRaisesRegex(RuntimeError, "untouched owned"):
                STAGE.abort_prepared(self.prefix, self.sha, "b" * 32, unit_root)
            with patch.object(STAGE, "gate_call", return_value={"frozen": True, "auxiliary": []}):
                with self.assertRaisesRegex(RuntimeError, "acquired"):
                    STAGE.abort_prepared(self.prefix, self.sha, token, unit_root)
            self.assertIsNotNone(STAGE.read_journal(self.prefix))
            STAGE.abort_prepared(self.prefix, self.sha, token, unit_root)
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(STAGE.current_revision(self.prefix), self.sha)

    def test_supersede_prepared_archives_only_proven_untouched_preparation(self):
        original = "a"*40
        failed = "b"*40
        replacement = "c"*40
        self.prefix.mkdir()
        (self.prefix / "current").symlink_to(Path("releases") / original)
        unit_root = self.root / "units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root / name).write_text("[Service]\n")
            (unit_root / name).chmod(0o644)
        record = dict(token="d"*32, previous=original, target=failed,
                      digests={original:"e"*64, failed:"e"*64}, phase="prepared",
                      selected=original, units=STAGE.snapshot_units(unit_root), auxiliary=[])
        STAGE.write_journal(self.prefix, record)
        pending = self.prefix / STAGE.JOURNAL
        before = pending.read_bytes()
        with patch.object(STAGE, "verify_release", return_value="e"*64), \
             patch.object(STAGE, "verify_processes") as processes, \
             patch.object(STAGE, "gate_call", return_value={"frozen":False,"auxiliary":[]}) as gate:
            with self.assertRaisesRegex(RuntimeError, "differ"):
                STAGE.supersede_prepared(self.prefix, failed, unit_root)
            gate.return_value = {"frozen":True,"auxiliary":[]}
            with self.assertRaisesRegex(RuntimeError, "acquired"):
                STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            self.assertEqual(pending.read_bytes(), before)
            gate.return_value = {"frozen":False,"auxiliary":[]}
            processes.side_effect = RuntimeError("process mismatch")
            with self.assertRaisesRegex(RuntimeError, "process mismatch"):
                STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            self.assertEqual(pending.read_bytes(), before)
            processes.side_effect = None
            STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            STAGE.supersede_prepared(self.prefix, replacement, unit_root)
        self.assertFalse(pending.exists())
        history = list((self.prefix / ".runtime-preparation-receipts").iterdir())
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].read_bytes(), before)
        self.assertEqual(history[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(STAGE.current_revision(self.prefix), original)

    def test_stage_only_retains_original_pointer(self):
        old=STAGE.stage(self.source,self.sha,self.prefix)
        (self.source/"gway_remote/mcp_http.py").write_text("print('new-runtime')\n")
        subprocess.run(["git","-C",str(self.source),"add","."],check=True)
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qm","candidate"],check=True)
        sha=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        staged=STAGE.stage(self.source,sha,self.prefix,stage_only=True)
        self.assertNotEqual(old,staged)
        self.assertEqual((self.prefix/"current").resolve(),old)
        self.assertFalse((self.prefix/"previous").exists())
        with self.assertRaisesRegex(RuntimeError,"guarded transition"):
            STAGE.stage(self.source,sha,self.prefix)
        self.guarded_switch(self.sha,sha)
        self.assertEqual((self.prefix/"current").resolve(),staged)

    def test_release_journal_recovery_rejects_wrong_token_revision_and_tampering(self):
        first=STAGE.stage(self.source,self.sha,self.prefix)
        (self.source/"gway_remote/mcp_http.py").write_text("print('candidate')\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","candidate"],check=True)
        revision=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        second=STAGE.stage(self.source,revision,self.prefix,stage_only=True)
        token="b"*32
        frozen=[False]
        def call(prefix,record,op):
            if op=="freeze":
                frozen[0]=True
            elif op=="thaw":
                frozen[0]=False
            elif op=="owner":
                return {"frozen":frozen[0]}
            else:
                self.assertTrue(frozen[0])
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",revision,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"frozen")
            with self.assertRaisesRegex(RuntimeError,"ownership mismatch"):
                STAGE.transition(self.prefix,"activate",revision,"c"*32)
            with self.assertRaisesRegex(RuntimeError,"revision mismatch"):
                STAGE.transition(self.prefix,"activate","d"*40,token)
            with self.assertRaisesRegex(RuntimeError,"pending runtime transition"):
                STAGE.stage(self.source,self.sha,self.prefix)
            STAGE.transition(self.prefix,"activate",revision,token)
            self.assertEqual((self.prefix/"current").resolve(),second)
            with self.assertRaisesRegex(RuntimeError,"verified current"):
                STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            data=first/"gway_remote/mcp_http.py"
            original=data.read_bytes()
            data.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                STAGE.transition(self.prefix,"rollback",self.sha,token)
            self.assertTrue(frozen[0])
            data.write_bytes(original)
            STAGE.transition(self.prefix,"rollback",self.sha,token)
            self.assertEqual((self.prefix/"current").resolve(),first)
            # Simulate lost ACK after thaw. Verified journal persists and
            # cannot select a different release or reopen another owner's gate.
            def lost(prefix,record,op):
                result=call(prefix,record,op)
                if op=="thaw":
                    raise OSError("lost thaw acknowledgement")
                return result
            with patch.object(STAGE,"gate_call",side_effect=lost):
                with self.assertRaisesRegex(OSError,"lost thaw"):
                    STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"verified")
            self.assertFalse(frozen[0])
            with self.assertRaisesRegex(RuntimeError,"not frozen"):
                STAGE.transition(self.prefix,"activate",revision,token)
            STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_lost_freeze_ack_reopens_same_owned_gateway_ledger(self):
        from datetime import datetime,timezone,timedelta
        import sqlite3
        from gway_remote.watchtower_exec_transport import RequestLedger
        STAGE.stage(self.source,self.sha,self.prefix)
        state=self.root/"private-state"
        state.mkdir(mode=0o700)
        ledger=RequestLedger(state/"requests.sqlite3")
        token="e"*32
        key="f"*32
        ledger.reserve(request_id=key,node="gway-001",command="true",
            principal="synthetic",host_key_sha256="a"*64,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat())
        before=ledger.get(key)
        def call(prefix,record,op):
            reopened=RequestLedger(ledger.path)
            if op=="freeze":
                return reopened.freeze_for_legacy_transition(record["token"])
            if op=="status":
                return reopened.transition_status(record["token"])
            if op=="owner":
                return reopened.transition_owner_status(record["token"])
            if op=="thaw":
                reopened.thaw_admission(record["token"])
                return {"thawed":True}
            self.fail(op)
        def lost(prefix,record,op):
            result=call(prefix,record,op)
            if op=="freeze":
                raise OSError("lost freeze acknowledgement")
            return result
        with patch.object(STAGE,"gate_call",side_effect=lost):
            with self.assertRaisesRegex(OSError,"lost freeze"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"prepared")
        self.assertTrue(ledger.transition_owner_status(token)["frozen"])
        with self.assertRaisesRegex(sqlite3.IntegrityError,"dispatch closed"):
            ledger.claim_dispatch(key)
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"resume",self.sha,token)
            STAGE.transition(self.prefix,"activate",self.sha,token)
            STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
        self.assertFalse(ledger.transition_owner_status(token)["frozen"])
        self.assertEqual(ledger.get(key),before)
        self.assertTrue(ledger.claim_dispatch(key))

    def test_busy_auxiliary_refuses_preparation_before_primary_freeze(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        token="e"*32
        with patch.object(STAGE,"gate_call",return_value={
                "frozen":False, "auxiliary":["coordination"],
                "auxiliary_not_ready":["coordination"]}) as call:
            with self.assertRaisesRegex(RuntimeError,"auxiliary preflight blocked: coordination"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
        self.assertEqual(call.call_count,1)
        self.assertEqual(call.call_args.args[2],"owner")
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(STAGE.current_revision(self.prefix),self.sha)

    def test_confirmed_freeze_rejection_compensates_and_archives(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root/name).write_text("[Service]\n")
            (unit_root/name).chmod(0o644)
        token="e"*32
        names=["coordination","coordination_canary"]
        frozen=[False]
        before=[]
        def call(prefix,record,op):
            self.assertEqual(record["token"],token)
            if op=="owner":
                return {"frozen":frozen[0],"auxiliary":names}
            if op=="freeze":
                before.append((prefix/STAGE.JOURNAL).read_bytes())
                frozen[0]=True
                raise STAGE.GateCallError("watchtower_gate freeze auxiliary_freeze_failed")
            if op=="thaw":
                frozen[0]=False
                return {"thawed":True,"auxiliary":names}
            self.fail(op)
        with patch.object(STAGE,"gate_call",side_effect=call), \
             patch.object(STAGE,"verify_processes") as verify:
            with self.assertRaisesRegex(STAGE.GateCallError,"auxiliary_freeze_failed recovered"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            self.assertEqual(verify.call_count,2)
        self.assertFalse(frozen[0])
        self.assertIsNone(STAGE.read_journal(self.prefix))
        receipts=list((self.prefix/".runtime-preparation-receipts").iterdir())
        self.assertEqual(len(receipts),1)
        self.assertEqual(receipts[0].read_bytes(),before[0])
        self.assertEqual(STAGE.current_revision(self.prefix),self.sha)

    def test_unknown_freeze_outcome_or_failed_proof_retains_preparation(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root/name).write_text("[Service]\n")
            (unit_root/name).chmod(0o644)
        token="e"*32
        names=["coordination"]
        owner={"frozen":False,"auxiliary":names}
        with patch.object(STAGE,"gate_call",side_effect=[
                owner,owner,STAGE.GateCallError("watchtower_gate freeze helper_timeout")]) as call, \
             patch.object(STAGE,"verify_processes") as verify:
            with self.assertRaisesRegex(STAGE.GateCallError,"helper_timeout"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            self.assertEqual(call.call_count,3)
            verify.assert_not_called()
        pending=self.prefix/STAGE.JOURNAL
        before=pending.read_bytes()
        with patch.object(STAGE,"gate_call") as call, \
             patch.object(STAGE,"verify_processes",side_effect=RuntimeError("identity not proven")):
            with self.assertRaisesRegex(RuntimeError,"untouched owned"):
                STAGE.recover_prepared(self.prefix,self.sha,"a"*32,unit_root)
            with self.assertRaisesRegex(RuntimeError,"identity not proven"):
                STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
            call.assert_not_called()
        self.assertEqual(pending.read_bytes(),before)
        with patch.object(STAGE,"verify_processes"), \
             patch.object(STAGE,"gate_call",side_effect=[
                 {"frozen":True,"auxiliary":names},
                 STAGE.GateCallError("watchtower_gate thaw owner_mismatch")]):
            with self.assertRaisesRegex(STAGE.GateCallError,"owner_mismatch"):
                STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
        self.assertEqual(pending.read_bytes(),before)
        with patch.object(STAGE,"verify_processes"), \
             patch.object(STAGE,"gate_call",side_effect=[
                 {"frozen":True,"auxiliary":names},
                 {"thawed":True,"auxiliary":names},
                 owner]):
            STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(list((self.prefix/".runtime-preparation-receipts").iterdir())[0].read_bytes(),before)

    def test_partial_freeze_cannot_omit_original_auxiliary_ledger(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        token="e"*32
        names=["coordination"]
        frozen=[False]
        def call(prefix,record,op):
            if op=="owner":
                return {"frozen":frozen[0],"auxiliary":names[:]}
            if op=="freeze":
                frozen[0]=True
                raise OSError("lost auxiliary freeze")
            self.fail(op)
        with patch.object(STAGE,"gate_call",side_effect=call):
            with self.assertRaisesRegex(OSError,"lost auxiliary freeze"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["auxiliary"],names)
            names.clear()
            with self.assertRaisesRegex(RuntimeError,"membership changed"):
                STAGE.transition(self.prefix,"resume",self.sha,token)
        self.assertTrue(frozen[0])

    def test_missing_pointer_with_previous_history_refuses_bootstrap(self):
        release=STAGE.stage(self.source,self.sha,self.prefix)
        (self.prefix/"previous").symlink_to(Path("releases")/self.sha)
        (self.prefix/"current").unlink()
        with self.assertRaisesRegex(RuntimeError,"retained history"):
            STAGE.stage(self.source,self.sha,self.prefix)
        self.assertEqual((self.prefix/"previous").resolve(),release)
        self.assertFalse((self.prefix/"current").exists())

    def test_repeated_stage_preserves_release_and_rejects_tampering(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((self.prefix / "previous").exists())
        (release / "gway_remote/mcp_http.py").write_text("tampered\n")
        with self.assertRaisesRegex(ValueError, "immutable release differs"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual((self.prefix / "current").resolve(), release)

    def test_rejects_writable_existing_code_without_switching_release(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        (release / "gway_remote/mcp_http.py").chmod(0o666)
        with self.assertRaisesRegex(ValueError, "immutable release differs"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual((self.prefix / "current").resolve(), release)

    def test_rejects_unsafe_existing_root_without_changing_permissions(self):
        self.prefix.mkdir(mode=0o755)
        self.prefix.chmod(0o777)
        with self.assertRaisesRegex(ValueError, "not group/world writable"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual(self.prefix.stat().st_mode & 0o777, 0o777)
        self.assertFalse((self.prefix / "current").exists())

    def test_rejects_root_owned_by_another_identity(self):
        self.prefix.mkdir(mode=0o755)
        with patch.object(STAGE.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(ValueError, "owned by the installer"):
                STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((self.prefix / "releases").exists())

    def test_rejects_symlink_ancestor_without_writing_target(self):
        real = self.root / "real"
        real.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "ancestors must not be symlinks"):
            STAGE.stage(self.source, self.sha, alias / "mcp")
        self.assertFalse((real / "mcp").exists())

    def test_requires_exact_commit_before_creating_destination(self):
        for revision in ("main", "HEAD", self.sha[:12], "--help"):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                STAGE.stage(self.source, revision, self.prefix)
        self.assertFalse(self.prefix.exists())

    def test_second_release_retains_previous_for_rollback(self):
        first = STAGE.stage(self.source, self.sha, self.prefix)
        (self.source / "gway_remote/mcp_http.py").write_text("print('second')\n")
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test", "-c",
                        "user.email=test@example.invalid", "commit", "-qam", "second"], check=True)
        second_sha = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        second = STAGE.stage(self.source, second_sha, self.prefix,stage_only=True)
        self.guarded_switch(self.sha,second_sha)
        self.assertEqual((self.prefix / "current").resolve(), second)
        self.assertEqual((self.prefix / "previous").resolve(), first)
        STAGE.stage(self.source, second_sha, self.prefix)
        self.assertEqual((self.prefix / "previous").resolve(), first)


class LocalMCPStartupTests(unittest.TestCase):
    revision = "a" * 40
    prefix = Path("/opt/gway-mcp")
    alias = b"/opt/gway-mcp/current/run.py"
    expected = b"/opt/gway-mcp/releases/" + b"a" * 40 + b"/run.py"
    wrong = b"/opt/gway-mcp/releases/" + b"b" * 40 + b"/run.py"

    def setUp(self):
        from types import SimpleNamespace
        from urllib.error import HTTPError

        self.now = 0.0
        self.proc = Mock()
        self.proc.stat.return_value.st_uid = 1234
        self.cmdline = Mock()
        self.procstat = Mock()
        self.procstat.read_text.return_value = "(python) " + " ".join(["0"] * 20)
        self.proc.__truediv__ = Mock(side_effect={"stat": self.procstat,
                                                 "cmdline": self.cmdline}.__getitem__)
        root = Mock()
        root.__truediv__ = Mock(return_value=self.proc)
        self.opener = Mock()
        self.opener.open.side_effect = HTTPError(
            "http://127.0.0.1:8770/mcp", 401, "Unauthorized", {}, None)
        for p in (
            patch.object(STAGE, "Path", return_value=root),
            patch.object(STAGE, "local_service", return_value={
                "ActiveState": "active", "MainPID": "42", "ControlPID": "0"}),
            patch.object(STAGE, "current_revision", return_value=self.revision),
            patch("pwd.getpwnam", return_value=SimpleNamespace(pw_uid=1234)),
            patch("urllib.request.build_opener", return_value=self.opener),
            patch("time.monotonic", side_effect=lambda: self.now),
            patch("time.sleep", side_effect=self.advance),
        ):
            p.start()
            self.addCleanup(p.stop)

    def advance(self, seconds):
        self.now += seconds

    @staticmethod
    def argv(launcher):
        return b"\0".join((b"/usr/bin/python3", b"-I", launcher, b"mcp_http")) + b"\0"

    def test_waits_only_until_the_same_process_pins_the_release(self):
        self.cmdline.read_bytes.side_effect = [self.argv(self.alias), self.argv(self.expected)]
        STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 0.05)
        self.opener.open.assert_called_once_with("http://127.0.0.1:8770/mcp", timeout=2)

    def test_waits_for_command_line_before_first_exec_and_alias_pin(self):
        self.cmdline.read_bytes.side_effect = [
            b"", b"(systemd)\0", self.argv(self.alias), self.argv(self.expected),
        ]
        STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 0.15)
        self.opener.open.assert_called_once()

    def test_persistent_unrecognized_command_line_times_out(self):
        self.cmdline.read_bytes.return_value = b"(systemd)\0"
        with self.assertRaisesRegex(RuntimeError, "did not pin"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 3.0)
        self.opener.open.assert_not_called()

    def test_wrong_owner_is_rejected_immediately_even_while_starting(self):
        self.proc.stat.return_value.st_uid = 5678
        self.cmdline.read_bytes.return_value = b""
        with self.assertRaisesRegex(RuntimeError, "owner does not match"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_not_called()

    def test_pinned_launcher_needs_no_wait(self):
        self.cmdline.read_bytes.return_value = self.argv(self.expected)
        state = STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(state["MainPID"], "42")
        self.assertEqual(self.now, 0)
        self.opener.open.assert_called_once()

    def test_unpinned_alias_times_out_without_http_acceptance(self):
        self.cmdline.read_bytes.return_value = self.argv(self.alias)
        with self.assertRaisesRegex(RuntimeError, "did not pin"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 3.0)
        self.opener.open.assert_not_called()

    def test_wrong_revision_fails_immediately(self):
        self.cmdline.read_bytes.return_value = self.argv(self.wrong)
        with self.assertRaisesRegex(RuntimeError, "revision not proven"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_not_called()

    def test_reused_pid_cannot_satisfy_startup_proof(self):
        self.cmdline.read_bytes.side_effect = [self.argv(self.alias), self.argv(self.expected)]
        self.procstat.read_text.side_effect = ["(python) " + "0 " * 20] * 2 + [
            "(python) " + "0 " * 19 + "1"]
        with self.assertRaisesRegex(RuntimeError, "process changed"):
            STAGE.verify_local(self.prefix, self.revision)
        self.opener.open.assert_not_called()

    def test_legacy_rollback_keeps_existing_alias_behavior(self):
        self.cmdline.read_bytes.return_value = self.argv(self.alias)
        STAGE.verify_local(self.prefix, self.revision, legacy=True)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_called_once()
