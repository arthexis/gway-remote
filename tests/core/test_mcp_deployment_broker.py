"""Offline bounded deployment broker tests: no deployment subprocesses."""
import os
import uuid
import fcntl
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import mcp_deployment_broker as broker

SHA = "a" * 40
DECL = {"schema": 1, "checkout": str(Path(__file__).resolve().parent),
        "runner": str(Path(__file__).resolve()),
        "revision": SHA}


class Result:
    returncode = 0


class BrokerTests(unittest.TestCase):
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

    def run_managed(self, application, *, state_dir, resolve, invoke):
        broker._private_state(state_dir)
        declaration = resolve(application)
        rid = uuid.uuid4().hex
        digest = broker._declaration_digest(declaration)
        broker._write_receipt(broker._request_path(rid, state_dir), {
            "application": application, "request_id": rid, "revision": declaration["revision"],
            "declaration_sha256": digest, "state": "running", "started_at": "fixture"})
        with patch.object(broker, "_capture_cgroup", return_value=("/fixture", "boot", "ns")), \
                patch.object(broker, "_cleanup_evidence", return_value=True):
            broker.run(application, request_id=rid, state_dir=state_dir, resolve=resolve,
                       invoke=invoke, expected_revision=declaration["revision"],
                       expected_declaration_sha256=digest)
            return broker.request_status(application, rid, state_dir=state_dir, resolve=resolve)

    def test_preview_does_not_execute(self):
        self.assertEqual(broker.preview("agentops", resolve=lambda _: DECL)["status"], "declared")

    def test_receipt_idempotency_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            def invoke(*args, **kwargs):
                calls.append((args, kwargs))
                return Result()
            with patch.object(broker, "_eligible", return_value=DECL):
                first = self.run_managed("agentops", state_dir=state, resolve=lambda _: DECL, invoke=invoke)
                second = self.run_managed("agentops", state_dir=state, resolve=lambda _: DECL, invoke=invoke)
            self.assertEqual(first["state"], "succeeded")
            self.assertEqual(second["state"], "succeeded")
            self.assertEqual(len(calls), 2)
            self.assertEqual(broker.status("agentops", state_dir=state, resolve=lambda _: DECL)["revision"], SHA)

    def test_provider_receipts_are_isolated_from_retired_fixed_service(self):
        # The old fixed service wrote status.json. Provider deployments use
        # their own status-<application>.json plus request receipts instead.
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            legacy = state / "status.json"
            legacy.write_bytes(b'{"schema":1,"application":"gway-remote","state":"succeeded"}\n')
            original = legacy.read_bytes()
            with patch.object(broker, "_eligible", return_value=DECL):
                first = self.run_managed("agentops", state_dir=state,
                                         resolve=lambda _: DECL, invoke=lambda *a, **k: Result())
                second = self.run_managed("odoo_gelectriic", state_dir=state,
                                          resolve=lambda _: DECL, invoke=lambda *a, **k: Result())
            self.assertEqual(legacy.read_bytes(), original)
            self.assertNotEqual(first["request_id"], second["request_id"])
            for application, receipt in (("agentops", first), ("odoo_gelectriic", second)):
                self.assertEqual(broker.status(application, state_dir=state, resolve=lambda _: DECL)
                                 ["request_id"], receipt["request_id"])

    def test_failed_runner_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(broker, "_eligible", return_value=DECL):
                receipt = self.run_managed("agentops", state_dir=Path(directory),
                                     resolve=lambda _: DECL,
                                     invoke=lambda *a, **k: type("Failure", (), {"returncode": 12})())
            self.assertEqual(receipt["state"], "failed")
            self.assertEqual(receipt["exit_code"], 12)

    def test_symlink_receipt_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "status-agentops.json").symlink_to("/etc/passwd")
            with self.assertRaises(PermissionError):
                broker.status("agentops", state_dir=state, resolve=lambda _: DECL)

    def test_corrupt_or_cross_application_receipt_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            receipt = state / "status-agentops.json"
            for data in ('not-json', '{"application":"other","state":"succeeded"}',
                         '{"application":"agentops","state":"unknown"}'):
                with self.subTest(data=data):
                    receipt.write_text(data)
                    with self.assertRaises(ValueError):
                        broker.status("agentops", state_dir=state, resolve=lambda _: DECL)

    def test_repeated_request_reinvokes_provider_for_active_revision_check(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            def invoke(*args, **kwargs):
                calls.append(True)
                return Result()
            with patch.object(broker, "_eligible", return_value=DECL):
                self.run_managed("agentops", state_dir=Path(directory), resolve=lambda _: DECL, invoke=invoke)
                self.run_managed("agentops", state_dir=Path(directory), resolve=lambda _: DECL, invoke=invoke)
            self.assertEqual(len(calls), 2)

    def test_concurrent_run_fails_closed_without_invoking_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            lock = state / broker.LOCK_NAME
            with lock.open("w") as stream:
                lock.chmod(0o600)
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                with patch.object(broker, "_eligible", return_value=DECL):
                    with self.assertRaises(BlockingIOError):
                        self.run_managed("agentops", state_dir=state, resolve=lambda _: DECL,
                                   invoke=lambda *a, **k: self.fail("must not execute"))
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def test_world_readable_state_directory_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            state.chmod(0o755)
            try:
                with patch.object(broker, "_eligible", return_value=DECL):
                    with self.assertRaises(PermissionError):
                        self.run_managed("agentops", state_dir=state, resolve=lambda _: DECL,
                                   invoke=lambda *a, **k: self.fail("must not execute"))
            finally:
                state.chmod(0o700)

    def test_runner_symlink_is_denied_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            target = checkout / "actual.sh"
            target.write_text("#!/bin/sh\nexit 0\n")
            target.chmod(0o700)
            runner = checkout / "deploy.sh"
            runner.symlink_to(target)
            declaration = {"checkout": str(checkout), "runner": str(runner),
                           "revision": SHA}
            with self.assertRaises(PermissionError):
                broker._eligible("agentops", resolve=lambda _: declaration)

    def test_group_writable_runner_and_checkout_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            runner = checkout / "deploy.sh"
            runner.write_text("#!/bin/sh\nexit 0\n")
            runner.chmod(0o700)
            declaration = {"checkout": str(checkout), "runner": str(runner),
                           "revision": SHA}
            try:
                runner.chmod(0o770)
                with self.assertRaises(PermissionError):
                    broker._eligible("agentops", resolve=lambda _: declaration)
                runner.chmod(0o700)
                checkout.chmod(0o770)
                with self.assertRaises(PermissionError):
                    broker._eligible("agentops", resolve=lambda _: declaration)
            finally:
                checkout.chmod(0o700)

    def test_same_uid_mutable_runner_is_currently_eligible_not_attested(self):
        """Characterize the unresolved trust boundary; do not claim immutability."""
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            runner = checkout / "deploy.sh"
            runner.write_text("#!/bin/sh\nexit 0\n")
            runner.chmod(0o700)
            declaration = {"checkout": str(checkout), "runner": str(runner),
                           "revision": SHA}
            self.assertEqual(broker._eligible("agentops", resolve=lambda _: declaration),
                             declaration)
            # Same UID can replace bytes without changing the declared SHA.
            runner.write_text("#!/bin/sh\nexit 1\n")
            self.assertEqual(broker._eligible("agentops", resolve=lambda _: declaration),
                             declaration)

    def test_lock_symlink_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / ".managed-provider.lock").symlink_to("/etc/passwd")
            with patch.object(broker, "_eligible", return_value=DECL):
                with self.assertRaises(PermissionError):
                    self.run_managed("agentops", state_dir=state, resolve=lambda _: DECL,
                               invoke=lambda *a, **k: Result())


if __name__ == "__main__":
    unittest.main()
