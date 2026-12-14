"""Bounded typed deployment lifecycle; no live privileged processes."""
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import tempfile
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
            assert (state / broker.PENDING).exists()
            assert accept(rid, deployment)["cleanup_pending"]
        with patch.object(broker, "_cleanup_evidence", return_value=True) as proof:
            final = observed(rid, deployment)
            assert final["state"] == "succeeded" and final["cleanup_verified"]
            proof.assert_called_once_with(broker._cleanup_id(rid),
                                          {"cgroup": "/fixture", "boot": "boot", "namespace": "ns"})
            assert not (state / broker.PENDING).exists()
            assert observed(rid, deployment) == final
            assert accept(rid, deployment) == final
            assert broker.status("sample", **opts) == final
        assert len(calls) == 1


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
        def lost(*a, **k):
            execute(rid, deployment, lambda *a, **k: subprocess.CompletedProcess([], 0))
            raise subprocess.TimeoutExpired(a, 10)
        with patch.object(broker, "_cleanup_evidence", return_value=False):
            result = broker.accept("sample", rid, expected_revision=declaration["revision"],
                                   spawn=lost, **opts)
            assert result["state"] == "running"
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
        assert not (deployment[1]["state_dir"] / broker.PENDING).exists()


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
            assert not (opts["state_dir"] / broker.PENDING).exists()
