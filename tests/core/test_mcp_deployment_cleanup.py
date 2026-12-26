"""Bounded typed deployment lifecycle; no live privileged processes."""
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from gway_remote import mcp_deployment_broker as broker


def fixture(tmp_path):
    tmp_path.chmod(0o700)
    runner = tmp_path / "deploy.sh"
    runner.write_text("#!/bin/sh\nexit 0\n")
    runner.chmod(0o700)
    declaration = {"schema": 1, "checkout": str(tmp_path), "runner": str(runner),
                   "revision": "a"*40}
    resolve = lambda _: declaration
    opts = {"state_dir": tmp_path, "resolve": resolve}
    return declaration, opts


def accept(rid, deployment):
    declaration, opts = deployment
    return broker.accept("sample", rid, expected_revision=declaration["revision"],
                         spawn=lambda *a, **k: None, **opts)


def observed(rid, deployment):
    return broker.request_status("sample", rid, **deployment[1])


def execute(rid, deployment, invoke):
    declaration, opts = deployment
    # The real worker acquires both locks and calls run; inject only the runner.
    real_run = broker.run
    with patch.object(broker, "run", side_effect=lambda *a, **kw:
                      real_run(*a, **kw, invoke=invoke)), \
         patch.object(broker, "_capture_cgroup", return_value=("/fixture", "boot", "ns")):
        return broker.worker("sample", rid, **opts)


class DeploymentCleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ledger = broker.Jobs(Path(tmp.name) / "jobs.sqlite3")
        gate = patch.object(broker, "Jobs", return_value=ledger)
        gate.start()
        self.addCleanup(gate.stop)
        active = patch.object(broker, "_require_current_package")
        active.start()
        self.addCleanup(active.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)
        self.deployment = fixture(self.tmp_path)

    def test_success_waits_for_cleanup_and_new_request_cannot_overlap(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        rid, second = "1"*32, "2"*32
        declaration, opts = deployment
        state = opts["state_dir"]
        accept(rid, deployment)
        calls = []
        def invoke(*a, **k):
            calls.append(True)
            return subprocess.CompletedProcess(a, 0)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            assert execute(rid, deployment, invoke)["cleanup_pending"]
            first = observed(rid, deployment)
            assert first["state"] == "running" and first["cleanup_pending"]
            assert "exit_code" not in first
            accept(second, deployment)
            blocked = execute(second, deployment, invoke)
            assert blocked["state"] == "failed"
            assert len(calls) == 1
            assert (broker._pending_path(state, "sample")).exists()
            assert accept(rid, deployment)["cleanup_pending"]
        with patch.object(broker, "_cleanup_evidence", return_value=True) as proof:
            final = observed(rid, deployment)
            assert final["state"] == "succeeded" and final["cleanup_verified"]
            proof.assert_called_once_with(broker._cleanup_id(rid),
                                          {"cgroup": "/fixture", "boot": "boot", "namespace": "ns"})
            assert not (broker._pending_path(state, "sample")).exists()
            assert observed(rid, deployment) == final
            assert accept(rid, deployment) == final
            assert broker.status("sample", **opts) == final
        assert len(calls) == 1


    def test_unsettled_checkout_blocks_alias_but_not_independent_application(self):
        declaration, opts = self.deployment
        state = opts["state_dir"]
        first, second, alias = ("1"*32, "2"*32, "3"*32)
        with tempfile.TemporaryDirectory(dir=state.parent) as other:
            second_decl, _ = fixture(Path(other))
            def resolve(app):
                return second_decl if app == "second" else declaration
            for name, rid in (("sample", first), ("second", second), ("alias", alias)):
                broker.accept(name, rid, expected_revision=declaration["revision"],
                              spawn=lambda *a, **kw: None, state_dir=state, resolve=resolve)
            from threading import Event
            entered, release = Event(), Event()
            def invoke(argv, **options):
                if options["cwd"] == declaration["checkout"]:
                    entered.set()
                    assert release.wait(10)
                return subprocess.CompletedProcess(argv, 0)
            runner = Mock(side_effect=invoke)
            real = broker.run
            def execute_app(name, rid):
                return broker.worker(name, rid, state_dir=state, resolve=resolve)
            with patch.object(broker, "_capture_cgroup", return_value=("/fixture", "boot", "ns")), \
                 patch.object(broker, "_cleanup_evidence", return_value=False), \
                 patch.object(broker, "run", side_effect=lambda *a, **kw: real(*a, **kw, invoke=runner)), \
                 ThreadPoolExecutor(1) as pool:
                active = pool.submit(execute_app, "sample", first)
                try:
                    assert entered.wait(5)
                    assert execute_app("second", second)["cleanup_pending"]
                    assert execute_app("alias", alias)["state"] == "failed"
                    assert runner.call_count == 2
                finally:
                    release.set()
                assert active.result(timeout=5)["cleanup_pending"]
            with patch.object(broker, "_cleanup_evidence", return_value=True):
                assert broker.request_status("second", second, state_dir=state, resolve=resolve)["cleanup_verified"]
                assert broker._pending_path(state, "sample").exists()
                assert broker.deployments_drained(state)

    def test_other_observer_finishes_during_pending_read(self):
        rid = "5"*32
        accept(rid, self.deployment)
        execute(rid, self.deployment, lambda *a, **k: subprocess.CompletedProcess([], 0))
        real = broker._trusted
        pending = broker._pending_path(self.tmp_path, "sample")
        def retire(path, **kw):
            if path == pending:
                with patch.object(broker, "_trusted", side_effect=real), \
                     patch.object(broker, "_cleanup_evidence", return_value=True):
                    assert observed(rid, self.deployment)["cleanup_verified"]
            return real(path, **kw)
        with patch.object(broker, "_trusted", side_effect=retire):
            result = broker.request_status("sample", rid, worker_claim=True, **self.deployment[1])
        assert result["state"] == "succeeded" and result["cleanup_verified"]

    def test_timeout_retains_fence_until_independent_proof(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        rid = "3"*32
        accept(rid, deployment)
        def timeout(*a, **k):
            assert k["timeout"] == 1800
            raise subprocess.TimeoutExpired(a, 1800)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            execute(rid, deployment, timeout)
            receipt = observed(rid, deployment)
            assert receipt["state"] == "running"
            assert receipt["cleanup_pending"] and receipt["reason"] == "runner_timeout"
            assert "finished_at" not in receipt
        with patch.object(broker, "_cleanup_evidence", return_value=True):
            receipt = observed(rid, deployment)
            assert receipt["state"] == "failed" and receipt["exit_code"] is None
            assert receipt["cleanup_verified"] and receipt["reason"] == "runner_timeout"
            assert receipt["finished_at"] >= receipt["outcome_at"]


    def test_worker_crash_never_replays_or_invents_success(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        rid = "4"*32
        accept(rid, deployment)
        def crash(*a, **k):
            raise SystemExit(7)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            with self.assertRaises(SystemExit):
                execute(rid, deployment, crash)
            assert observed(rid, deployment)["cleanup_pending"]
            with self.assertRaises(PermissionError):
                execute(rid, deployment, lambda *a, **k: self.fail("replayed"))
        with patch.object(broker, "_cleanup_evidence", return_value=True):
            receipt = observed(rid, deployment)
            assert receipt["state"] == "uncertain"
            assert receipt["cleanup_verified"] and receipt["exit_code"] is None
            assert accept(rid, deployment) == receipt


    def test_legacy_running_receipt_blocks_new_work(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        _, opts = deployment
        path = opts["state_dir"] / "status-sample.json"
        old = {"application": "sample", "state": "running", "revision": "b"*40}
        broker._write_receipt(path, old)
        raw = path.read_bytes()
        rid = "5"*32
        accept(rid, deployment)
        receipt = execute(rid, deployment, lambda *a, **k: self.fail("overlap"))
        assert receipt["state"] == "failed"
        assert path.read_bytes() == raw


    def test_unmanaged_invocation_rejected(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        with self.assertRaises(PermissionError):
            broker.run("sample", **deployment[1],
                       invoke=lambda *a, **k: self.fail("unmanaged execution"))


    def test_fixed_managed_launch_uses_existing_user_manager(self):
        rid = "6"*32
        with patch.object(broker, "user_manager_env", return_value={"PATH": "/usr/bin:/bin"}) as env, \
             patch.object(broker.subprocess, "run") as run:
            argv = broker._worker_argv("sample", rid)
            broker._launch_worker(argv)
            command = run.call_args.args[0]
            assert command[:3] == ["systemd-run", "--user", "--collect"]
            assert "--unit=" + broker.unit_name(broker._cleanup_id(rid)) in command
            assert "--property=RuntimeMaxSec=1810" in command
            assert "--property=KillMode=control-group" in command
            assert command[-len(argv):] == argv
            assert run.call_args.kwargs["env"] == env.return_value


    def test_lost_launch_ack_cannot_overwrite_worker_claim(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        declaration, opts = deployment
        rid = "7"*32
        # Model a real asynchronous systemd child. It can claim its receipt
        # while the parent holds the SQLite writer lock, but cannot enter the
        # runner until the parent returns and releases admission.
        path = broker._request_path(rid, opts["state_dir"])
        with ThreadPoolExecutor(max_workers=1) as pool, \
             patch.object(broker, "_cleanup_evidence", return_value=False):
            children = []
            def lost(*a, **k):
                children.append(pool.submit(execute, rid, deployment,
                    lambda *a, **k: subprocess.CompletedProcess([], 0)))
                deadline = time.monotonic() + 2
                while json.loads(path.read_text())["state"] != "running":
                    if time.monotonic() >= deadline:
                        self.fail("child did not claim")
                    time.sleep(.01)
                raise subprocess.TimeoutExpired(a, 10)
            result = broker.accept("sample", rid, expected_revision=declaration["revision"],
                                   spawn=lost, **opts)
            assert result["state"] in {"running", "uncertain"}
            assert children[0].result(timeout=5)["cleanup_pending"]
            assert observed(rid, deployment)["cleanup_pending"]
        with patch.object(broker, "_cleanup_evidence", return_value=True):
            assert observed(rid, deployment)["state"] == "succeeded"


    def test_missing_cgroup_binding_never_starts_runner(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        rid = "8"*32
        accept(rid, deployment)
        with patch.object(broker, "_capture_cgroup", side_effect=RuntimeError("missing binding")), \
             patch.object(broker.subprocess, "run", side_effect=AssertionError("runner invoked")):
            assert broker.worker("sample", rid, **deployment[1])["state"] == "failed"
        assert not (broker._pending_path(deployment[1]["state_dir"], "sample")).exists()


    def test_kernel_populated_and_namespace_evidence_controls_fence(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        from gway_remote import node_exec_worker as worker
        rid = "9"*32
        accept(rid, deployment)
        cgroups = tmp_path / "cgroups"
        cgroups.mkdir()
        unit = broker.unit_name(broker._cleanup_id(rid))
        group = cgroups / unit
        group.mkdir()
        events = group / "cgroup.events"
        events.write_text("populated 1\n")
        with patch.object(broker, "_capture_cgroup", return_value=("/"+unit, "boot", "ns")), \
             patch.object(worker, "CGROUP_ROOT", cgroups), \
             patch.object(worker, "_cgroup_identity", return_value=("boot", "ns")):
            real_run = broker.run
            with patch.object(broker, "run", side_effect=lambda *a, **kw:
                              real_run(*a, **kw, invoke=lambda *a, **k: subprocess.CompletedProcess([], 0))):
                broker.worker("sample", rid, **deployment[1])
            assert observed(rid, deployment)["cleanup_pending"]
            events.write_text("populated 0\n")
            with patch.object(worker, "_cgroup_identity", return_value=("boot", "other")):
                assert observed(rid, deployment)["cleanup_pending"]
            assert observed(rid, deployment)["cleanup_verified"]


    def test_interrupted_publication_reconciles_without_rewriting_terminal(self):
        deployment = self.deployment
        tmp_path = self.tmp_path
        rid = "a"*32
        _, opts = deployment
        accept(rid, deployment)
        execute(rid, deployment, lambda *a, **k: subprocess.CompletedProcess([], 0))
        real_write = broker._write_receipt
        def fail_aggregate(path, receipt):
            if path.name == "status-sample.json":
                raise OSError("fixture interrupted after terminal receipt")
            real_write(path, receipt)
        with patch.object(broker, "_cleanup_evidence", return_value=True), \
             patch.object(broker, "_write_receipt", side_effect=fail_aggregate):
            with self.assertRaises(OSError):
                observed(rid, deployment)
        path = broker._request_path(rid, opts["state_dir"])
        before = path.read_bytes()
        with patch.object(broker, "_cleanup_evidence", return_value=True):
            assert observed(rid, deployment)["state"] == "succeeded"
            assert path.read_bytes() == before
            assert not (broker._pending_path(opts["state_dir"], "sample")).exists()

    def test_frozen_executor_blocks_new_typed_claim_and_runner(self):
        ledger = broker.Jobs()
        token = "f"*32
        rid, next_id = "b"*32, "c"*32
        accept(rid, self.deployment)
        declaration, opts = self.deployment
        ledger.freeze_admission(token)
        with self.assertRaisesRegex(PermissionError, "admission frozen"):
            broker.accept("sample", next_id, expected_revision=declaration["revision"],
                          spawn=lambda *a, **k: self.fail("spawned during freeze"), **opts)
        self.assertFalse(broker._request_path(next_id, opts["state_dir"]).exists())
        self.assertEqual(accept(rid, self.deployment)["state"], "accepted")
        result = execute(rid, self.deployment, lambda *a, **k: self.fail("ran during freeze"))
        self.assertEqual(result["state"], "failed")
        self.assertFalse((broker._pending_path(opts["state_dir"], "sample")).exists())
        self.assertTrue(broker.deployments_drained(opts["state_dir"]))
        ledger.thaw_admission(token)
        self.assertEqual(accept(next_id, self.deployment)["state"], "accepted")

    def test_freeze_serializes_with_claim_and_launch_ack(self):
        import threading
        ledger = broker.Jobs()
        declaration, opts = self.deployment
        token, rid = "e"*32, "d"*32
        started, release, frozen = (threading.Event() for _ in range(3))
        def launch(*a, **k):
            started.set()
            if not release.wait(2):
                self.fail("fixture release missing")
        def freeze():
            ledger.freeze_admission(token)
            frozen.set()
        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = pool.submit(broker.accept, "sample", rid,
                expected_revision=declaration["revision"], spawn=launch, **opts)
            self.assertTrue(started.wait(2))
            freezing = pool.submit(freeze)
            try:
                self.assertFalse(frozen.wait(.1))
            finally:
                release.set()
            self.assertEqual(accepted.result(timeout=5)["state"], "accepted")
            freezing.result(timeout=5)
        self.assertTrue(frozen.is_set())
        self.assertEqual(execute(rid, self.deployment,
            lambda *a, **k: self.fail("late runner entered during freeze"))["state"], "failed")

    def test_superseded_package_rejected_after_thaw(self):
        rid = "e"*32
        accept(rid, self.deployment)
        with patch.object(broker, "_require_current_package",
                          side_effect=PermissionError("deployment worker package superseded")):
            result = execute(rid, self.deployment,
                             lambda *a, **k: self.fail("stale package runner"))
        self.assertEqual(result["state"], "failed")
        self.assertFalse((broker._pending_path(self.tmp_path, "sample")).exists())

    def test_package_drain_keeps_pending_cleanup_and_worker_lock(self):
        import fcntl, os
        rid = "f"*32
        accept(rid, self.deployment)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            execute(rid, self.deployment, lambda *a, **k: subprocess.CompletedProcess([], 0))
            self.assertFalse(broker.deployments_drained(self.tmp_path))
        with patch.object(broker, "_cleanup_evidence", return_value=True):
            self.assertTrue(broker.deployments_drained(self.tmp_path))
        path = self.tmp_path/(".request-lock-request-"+rid)
        fd = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(broker.deployments_drained(self.tmp_path))
        finally:
            os.close(fd)
        self.assertTrue(broker.deployments_drained(self.tmp_path))

    def test_installer_gate_requires_broker_drain_on_both_boundaries(self):
        import io
        from contextlib import redirect_stdout
        from gway_remote import node_exec_update_gate as gate
        ledger = broker.Jobs()
        token = "9"*32
        rid = "8"*32
        accept(rid, self.deployment)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            execute(rid, self.deployment, lambda *a, **k: subprocess.CompletedProcess([], 0))
        ledger.freeze_admission(token)
        with patch.object(gate.w, "Jobs", return_value=ledger), \
             patch.object(gate.w, "require_account"), \
             patch.object(gate, "units_drained", return_value=True), \
             patch.object(gate, "deployments_drained", side_effect=lambda:
                          broker.deployments_drained(self.tmp_path)), \
             patch.object(broker, "_cleanup_evidence", return_value=False):
            out = io.StringIO()
            with patch("sys.argv", ["gate", "drain", token]), redirect_stdout(out):
                gate.main()
            self.assertFalse(json.loads(out.getvalue())["ready"])
            with patch("sys.argv", ["gate", "thaw", token]):
                with self.assertRaisesRegex(RuntimeError, "not drained"):
                    gate.main()
        with ledger.connection() as db:
            self.assertIsNotNone(db.execute("SELECT token FROM job_admission_gate").fetchone())
        with patch.object(gate.w, "Jobs", return_value=ledger), \
             patch.object(gate.w, "require_account"), \
             patch.object(gate, "units_drained", return_value=True), \
             patch.object(gate, "deployments_drained", side_effect=lambda:
                          broker.deployments_drained(self.tmp_path)), \
             patch.object(broker, "_cleanup_evidence", return_value=True):
            out = io.StringIO()
            with patch("sys.argv", ["gate", "drain", token]), redirect_stdout(out):
                gate.main()
            self.assertTrue(json.loads(out.getvalue())["ready"])
            with patch("sys.argv", ["gate", "thaw", token]), redirect_stdout(io.StringIO()):
                gate.main()
        with ledger.connection() as db:
            self.assertIsNone(db.execute("SELECT token FROM job_admission_gate").fetchone())

    def test_legacy_history_remains_unchanged(self):
        rid = "3"*32
        path = broker._request_path(rid, self.tmp_path)
        broker._write_receipt(path, {"application": "sample", "request_id": rid,
            "state": "accepted", "started_at": "2026-11-25T14:42:08+00:00",
            "revision": "a"*40, "declaration_sha256": "b"*64})
        raw = path.read_bytes()
        self.assertTrue(broker.deployments_drained(self.tmp_path))
        self.assertEqual(path.read_bytes(), raw)
        # A running aggregate without a kernel binding cannot be retired.
        broker._write_receipt(self.tmp_path/"status-sample.json",
                              {"application": "sample", "state": "running"})
        self.assertFalse(broker.deployments_drained(self.tmp_path))
        self.assertEqual(path.read_bytes(), raw)

    def test_legacy_dispatcher_scan_fails_closed(self):
        from gway_remote import node_exec_update_gate as gate
        for args in ("/usr/bin/python3 -m gway_remote.node_exec_protocol",
                     "python3 -I -B -c import runpy; gway_remote.mcp_deployment_broker",
                     "/bin/sh /tmp/checkout/broker-deploy.sh"):
            with patch.object(gate.subprocess, "run", return_value=
                              subprocess.CompletedProcess([], 0, args, "")):
                self.assertFalse(gate.legacy_dispatchers_drained())
        with patch.object(gate.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0, "python3 unrelated.py\n", "")):
            self.assertTrue(gate.legacy_dispatchers_drained())
