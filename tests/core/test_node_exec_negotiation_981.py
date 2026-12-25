"""Negotiated runtime profiles: real ledgers, simulated authenticated node RPC."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from gway_remote import node_exec_protocol as protocol, node_exec_worker as w
from gway_remote import node_exec_profile_policy as policy
from gway_remote.watchtower_exec_auth import AuthorizedExecution
from gway_remote.watchtower_exec_transport import RequestLedger, DormantRelay
from gway_remote.node_exec_contract import EXPERIMENTAL_RUNTIME_PROFILES, DEFAULT_MEMORY_BYTES
from gway_remote.node_exec_profile_policy import allowed_profiles as real_policy


class NegotiatedProfiles981(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.jobs = w.Jobs(self.path / "jobs.sqlite3", max_active=4)
        self.ledger = RequestLedger(self.path / "requests.sqlite3")
        self.principal = "a" * 24
        self.node = SimpleNamespace(node="gway-001", host_key_sha256="b"*64)
        self.transport = Mock()
        self.transport.node = self.node
        self.transport.invoke.side_effect = self.invoke
        self.relay = DormantRelay(self.ledger,self.transport,enabled=True)
        self.auth = AuthorizedExecution(self.ledger,None,self.relay,enabled=True)
        self.calls = []
        self.gateway_policy = dict(EXPERIMENTAL_RUNTIME_PROFILES)
        self.node_policy = dict(EXPERIMENTAL_RUNTIME_PROFILES)
        self.launch = Mock()
        self.mode = None
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(self.auth,"_current_eligibility"))
        stack.enter_context(patch.object(w,"require_account"))
        stack.enter_context(patch.object(w,"selected_user",return_value="synthetic"))
        stack.enter_context(patch.object(w,"user_manager_env",return_value={}))
        stack.enter_context(patch.object(w,"configured_max_active",return_value=4))
        stack.enter_context(patch.object(w,"profile_memory_capacity",return_value=2**31))
        stack.enter_context(patch.object(w,"memory_delegated",return_value=True))
        stack.enter_context(patch.object(protocol,"require_account"))
        stack.enter_context(patch.object(policy,"allowed_profiles",side_effect=lambda n:self.gateway_policy))
        original = self.jobs.submit
        stack.enter_context(patch.object(self.jobs,"submit",side_effect=lambda *a,**kw:original(*a,**kw,execute=self.launch)))

    def invoke(self,payload,*,deadline=None):
        if deadline is not None:
            import time
            self.assertGreater(deadline,time.monotonic())
        self.calls.append(dict(payload))
        if self.mode == "old" and payload["operation"] == "runtime_profiles":
            raise ValueError("invalid operation")
        with patch.object(policy,"allowed_profiles",side_effect=lambda n:self.node_policy):
            reply = protocol.serve_one(json.dumps(payload).encode(),jobs=self.jobs,
                                       hostname=self.node.node,trusted_relay=True)
        if self.mode == "lost" and payload["operation"] == "submit_profile":
            raise OSError("lost acknowledgement")
        if self.mode == "wrong" and payload["operation"] == "result_profile":
            return {**reply,"runtime_seconds":60}
        if self.mode == "wrong-memory" and payload["operation"] == "result_profile":
            return {**reply,"memory_max_bytes":DEFAULT_MEMORY_BYTES}
        return reply

    def start(self,key,profile):
        return self.auth.exec(principal=self.principal,request_id=key,node=self.node.node,
                              command="true",profile=profile)

    def finish(self,key):
        with self.jobs.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            w._permit_profile_transition(db,key,True)
            db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?",(w.utcnow(),key))
            db.execute("INSERT INTO job_cleanup (id,cgroup,boot,namespace,outcome,exit_code,output) VALUES (?,?,?,?,?,?,?)",
                       (key,"/synthetic/"+w.unit_name(key),"boot","namespace","succeeded",0,b"ok"))
            w._permit_profile_transition(db,key,False)
        with patch.object(w,"_cleanup_evidence",return_value=True):
            self.jobs.result(key)

    def automatic(self, key, seconds, memory):
        return self.auth.exec(principal=self.principal, request_id=key, node=self.node.node,
                              command="true", profile="auto", min_runtime_seconds=seconds,
                              min_memory_mib=memory)

    def test_busy_ordinary_is_durable_and_never_submitted_twice(self):
        self.jobs.max_active = 1
        self.automatic("1"*32, 1, 1)
        key = "2"*32
        result = self.automatic(key, 1, 1)
        self.assertEqual((result["status"], result["reason"]), ("failed", "capacity_exhausted"))
        with self.assertRaises(ValueError):
            self.jobs.row(key)
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(self.automatic(key, 1, 1), result)
        reopened = RequestLedger(self.ledger.path)
        relay = DormantRelay(reopened, self.transport, enabled=True)
        receipt = relay.result(key)
        self.assertEqual(receipt["reason"], "capacity_exhausted")
        self.assertEqual(relay.cancel(key), receipt)
        self.assertEqual(len(self.calls), 2)
        with self.assertRaises(PermissionError):
            self.auth.result(principal="b"*24, request_id=key)

    def test_busy_requires_exact_reply_and_typed_exception(self):
        for index, extra in enumerate(({"node": "wrong"}, {"request_id": "0"*32}, {"extra": True})):
            key = str(index+1)*32
            self.transport.invoke.side_effect = lambda req: {
                "node": req["node"], "request_id": req["request_id"],
                "status": "rejected", "reason": "capacity_exhausted", **extra}
            self.assertEqual(self.automatic(key, 1, 1)["status"], "uncertain")
            self.assertIsNone(self.ledger.profile_rejection(key))
        self.jobs.submit.side_effect = RuntimeError("executor busy")
        with self.assertRaises(RuntimeError):
            self.invoke(dict(operation="submit", node=self.node.node, command="true", request_id="8"*32))

    def test_refresh_reconnects_once_with_same_deadline_and_never_replays_submit(self):
        attempts = []
        def drop(payload, *, deadline):
            attempts.append((payload, deadline))
            if len(attempts) == 1 or payload["operation"] == "submit_profile":
                raise ConnectionResetError()
            return self.invoke(payload, deadline=deadline)
        self.transport.invoke.side_effect = drop
        self.assertEqual(self.start("4"*32, "standard")["status"], "uncertain")
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(len(attempts), 3)
        self.transport.invoke.side_effect = TimeoutError()
        with self.assertRaises(PermissionError):
            self.start("5"*32, "standard")
        self.assertEqual(self.transport.invoke.call_count, 5)

    def test_controller_unavailable_and_loss_between_negotiation_and_submit(self):
        with patch.object(w, "memory_delegated", return_value=False):
            with self.assertRaises(PermissionError):
                self.start("a"*32, "standard")
        with patch.object(w, "memory_delegated", side_effect=[True, False]):
            self.assertEqual(self.start("b"*32, "standard")["reason"], "capacity_or_admission")
        self.launch.assert_not_called()
        self.assertEqual(self.start("c"*32, "standard")["status"], "dispatched")

    def test_worker_verifies_actual_limit_before_payload_and_preserves_cleanup(self):
        for i, limit in enumerate((None, "max", "134217728", "536870912")):
            key = str(i+1)*32
            self.start(key, "standard")
            group = "/synthetic/" + w.unit_name(key)
            path = self.path / group[1:]
            path.mkdir(parents=True)
            if limit:
                (path / "memory.max").write_text(limit)
            with patch.object(w, "CGROUP_ROOT", self.path), patch.object(w, "Jobs", return_value=self.jobs), \
                    patch.object(w, "_capture_cgroup", return_value=(group, "boot", "ns")), \
                    patch.object(w, "command_environment", return_value={"PATH": "/usr/bin:/bin"}), \
                    patch.object(w.subprocess, "Popen", wraps=w.subprocess.Popen) as launch:
                w.worker(self.jobs.path, key, managed=True)
                self.assertEqual(launch.call_count, int(limit == "536870912"))
            with patch.object(w, "_cleanup_evidence", return_value=False):
                self.assertEqual(self.jobs.result(key)["status"], "running")
            with patch.object(w, "_cleanup_evidence", return_value=True):
                receipt = self.auth.result(principal=self.principal, request_id=key)
                self.assertEqual(receipt["status"], "succeeded" if limit == "536870912" else "failed")
                self.assertEqual(receipt["request_id"], key)
                if limit != "536870912":
                    self.assertEqual(receipt["stdout"], "memory_limit_unverified")

    def test_expired_queued_command_never_starts(self):
        key = "e"*32
        self.automatic(key, 1, 1)
        with patch.object(w, "Jobs", return_value=self.jobs), patch.object(w, "_is_stale", return_value=True), \
                patch.object(w.subprocess, "Popen") as launch:
            w.worker(self.jobs.path, key)
            launch.assert_not_called()
        self.assertEqual(self.jobs.result(key)["status"], "failed")

    def test_auto_boundaries_and_invalid_requirements(self):
        from gway_remote.node_exec_contract import auto_candidates, validate_profile_request
        for runtime, memory, expected in (
                (60, 128, None), (61, 128, "standard"), (1, 129, "standard"),
                (300, 512, "standard"), (301, 1, "extended"),
                (1, 513, "extended"), (900, 1024, "extended")):
            self.assertEqual(auto_candidates(runtime, memory)[0], expected)
        for args in ({"profile": "auto"}, {"min_memory_mib": 128},
                     {"profile": "standard", "min_runtime_seconds": 30}):
            with self.assertRaises(ValueError):
                validate_profile_request(args)
        for runtime, memory in ((0, 1), (True, 64), (60, 1.5), (901, 128), (1, 1025)):
            with self.assertRaises(ValueError):
                self.automatic("a"*32, runtime, memory)
        self.assertFalse(self.calls)

    def test_auto_default_keeps_v1_and_does_not_poll(self):
        self.assertEqual(self.automatic("a"*32, 60, 128)["status"], "dispatched")
        self.assertEqual([c["operation"] for c in self.calls], ["submit"])
        self.assertNotIn("profile", self.calls[0])
        self.assertIsNone(self.ledger.profile_binding("a"*32))

    def test_auto_selects_smallest_and_never_retries_capacity(self):
        self.assertEqual(self.automatic("a"*32, 61, 1)["profile"], "standard")
        rejected = self.automatic("b"*32, 900, 1024)
        self.assertEqual(rejected["reason"], "capacity_or_admission")
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual([c["operation"] for c in self.calls],
                         ["runtime_profiles", "submit_profile"] * 2)

    def test_auto_intersection_and_recovery_after_policy_change(self):
        self.node_policy.pop("standard")
        self.mode = "lost"
        receipt = self.automatic("a"*32, 180, 256)
        self.assertEqual((receipt["profile"], receipt["status"]), ("extended", "uncertain"))
        self.gateway_policy.clear()
        self.node_policy.clear()
        self.assertEqual(self.automatic("a"*32, 180, 256), receipt)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.launch.call_count, 1)
        with self.assertRaises(PermissionError):
            self.automatic("b"*32, 180, 256)
        self.assertEqual(len(self.calls), 2)

    def test_auto_no_silent_downgrade_or_renegotiation(self):
        self.gateway_policy.pop("extended")
        with self.assertRaises(PermissionError):
            self.automatic("b"*32, 301, 1)
        self.assertFalse(self.calls)
        self.automatic("a"*32, 100, 256)
        with self.assertRaises(PermissionError):
            self.automatic("a"*32, 301, 1)
        self.assertEqual(len(self.calls), 2)

    def test_bilateral_negotiation_and_async_receipt_binding(self):
        key="1"*32
        result=self.start(key,"extended")
        self.assertEqual(result["status"],"dispatched")
        self.assertEqual(result["runtime_seconds"],900)
        self.assertEqual([x["operation"] for x in self.calls],["runtime_profiles","submit_profile"])
        self.assertEqual(result["profile_version"], 3)
        self.assertEqual(result["memory_max_bytes"], 2**30)
        self.assertEqual(self.ledger.profile_binding(key),{"profile":"extended","seconds":900,"memory_max_bytes":2**30})
        self.assertEqual(self.jobs.runtime_memory_binding(key), 2**30)
        self.assertIn("--property=MemoryMax=1073741824", self.launch.call_args.args[0])
        self.assertEqual(self.jobs.runtime_profile_binding(key),900)
        self.assertIn("--property=RuntimeMaxSec=910",self.launch.call_args.args[0])
        self.assertEqual(self.launch.call_count,1)
        self.start(key,"extended")
        self.assertEqual(len(self.calls),2)
        with self.assertRaises(PermissionError):
            self.start(key,"standard")
        with self.assertRaises(PermissionError):
            self.start(key,None)
        self.gateway_policy={}
        self.node_policy={}
        self.finish(key)
        data=self.auth.result(principal=self.principal,request_id=key)
        self.assertEqual((data["status"],data["runtime_seconds"],data["stdout"]),("succeeded",900,"ok"))
        self.assertEqual(self.ledger.get(key)["state"],"succeeded")
        self.assertEqual(self.auth.cancel(principal=self.principal,request_id=key)["status"],"succeeded")
        with self.assertRaises(PermissionError):
            self.auth.result(principal="b"*24,request_id=key)

    def test_denied_and_legacy_negotiation_never_submit(self):
        self.gateway_policy={}
        with self.assertRaises(PermissionError):
            self.start("2"*32,"standard")
        self.assertEqual(self.calls,[])
        self.gateway_policy=dict(EXPERIMENTAL_RUNTIME_PROFILES)
        self.node_policy={}
        with self.assertRaises(PermissionError):
            self.start("3"*32,"standard")
        self.mode="old"
        with self.assertRaises(PermissionError):
            self.start("4"*32,"extended")
        self.assertTrue(all(x["operation"]=="runtime_profiles" for x in self.calls))
        self.launch.assert_not_called()
        for key in ("2"*32,"3"*32,"4"*32):
            with self.assertRaises(ValueError):
                self.ledger.get(key)

    def test_memory_capability_required_before_reservation(self):
        original = self.transport.invoke.side_effect
        for index, changes in enumerate((
                {"memory_profile_version": None},
                {"profile_memory_bytes": {"standard": DEFAULT_MEMORY_BYTES}},
                {"memory_capacity_bytes": 512 * 2**20},
                {"slot_capacity":3},
                {"profile_slot_costs":{"default":1,"standard":1,"extended":1}})):
            with self.subTest(changes=changes):
                self.transport.invoke.side_effect = lambda payload, **kw: {**original(payload, **kw), **changes}
                key = ("%032x" % (100 + index))
                with self.assertRaises(PermissionError):
                    self.start(key, "standard")
                with self.assertRaises(ValueError):
                    self.ledger.get(key)
        self.launch.assert_not_called()

    def test_aggregate_memory_and_reserved_ordinary_slot(self):
        with patch.object(w, "profile_memory_capacity", return_value=1280 * 2**20):
            self.assertEqual(self.start("1"*32, "extended")["status"], "dispatched")
            result = self.start("2"*32, "standard")
            self.assertEqual((result["status"], result["reason"]), ("failed", "capacity_or_admission"))
            self.jobs.submit(self.node.node, "true", request_id="3"*32)
            self.assertIn("--property=MemoryMax=134217728", self.launch.call_args.args[0])
            self.finish("1"*32)
            self.assertEqual(self.start("4"*32, "standard")["status"], "dispatched")
            self.assertIn("--property=MemoryMax=536870912", self.launch.call_args.args[0])

    def test_concurrent_memory_reservations_are_atomic(self):
        from concurrent.futures import ThreadPoolExecutor
        def submit(key):
            try:
                self.jobs.submit(self.node.node, "true", request_id=key,
                                 experimental_profile="standard", memory_max_bytes=512*2**20)
            except w.ExecutorBusy:
                return False
            return True
        with patch.object(w, "profile_memory_capacity", return_value=896*2**20):
            with ThreadPoolExecutor(max_workers=2) as pool:
                accepted = list(pool.map(submit, ("1"*32, "2"*32)))
            self.assertEqual(sorted(accepted), [False, True])
            self.jobs.submit(self.node.node, "true", request_id="3"*32)
        self.assertEqual(self.launch.call_count, 2)

    def test_four_weighted_slots_and_release(self):
        self.assertEqual(self.start("1"*32,"standard")["status"],"dispatched")
        self.assertEqual(self.start("2"*32,"standard")["status"],"dispatched")
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),4)
        with self.assertRaises(w.ExecutorBusy):
            self.jobs.submit(self.node.node,"true",request_id="3"*32)
        self.finish("1"*32)
        self.finish("2"*32)
        self.assertEqual(self.start("4"*32,"extended")["status"],"dispatched")
        self.jobs.submit(self.node.node,"true",request_id="5"*32)
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),4)
        self.assertEqual(self.start("6"*32,"standard")["status"],"failed")
        self.finish("4"*32)
        self.assertEqual(self.start("7"*32,"standard")["status"],"dispatched")
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),3)

    def test_eight_weighted_slots_preserve_independent_memory_and_release(self):
        self.jobs.max_active = 8
        with patch.object(w, "configured_max_active", return_value=8):
            self.assertEqual(self.start("1"*32, "extended")["status"], "dispatched")
            self.assertEqual(self.start("2"*32, "standard")["status"], "dispatched")
            for index in range(3, 6):
                self.jobs.submit(self.node.node, "true", request_id=str(index)*32)
            with self.jobs.connection() as db:
                self.assertEqual(self.jobs.active_slots(db), 8)
            with self.assertRaises(w.ExecutorBusy):
                self.jobs.submit(self.node.node, "true", request_id="6"*32)
            self.finish("1"*32)
            self.assertEqual(self.start("7"*32, "standard")["status"], "dispatched")
            with self.jobs.connection() as db:
                self.assertEqual(self.jobs.active_slots(db), 7)

    def test_eight_basic_jobs_without_special_slot_reservation(self):
        self.jobs.max_active = 8
        for index in range(1, 9):
            self.jobs.submit(self.node.node, "true", request_id=str(index)*32)
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db), 8)
        with self.assertRaises(w.ExecutorBusy):
            self.jobs.submit(self.node.node, "true", request_id="9"*32)
        self.finish("1"*32)
        self.jobs.submit(self.node.node, "true", request_id="9"*32)

    def test_default_and_mixed_weighted_pool(self):
        for index in range(1,5):
            self.jobs.submit(self.node.node,"true",request_id=str(index)*32)
        with self.assertRaises(w.ExecutorBusy):
            self.jobs.submit(self.node.node,"true",request_id="5"*32)
        self.finish("1"*32)
        self.finish("2"*32)
        self.assertEqual(self.start("6"*32,"standard")["status"],"dispatched")
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),4)
        self.assertEqual(self.start("7"*32,"extended")["status"],"failed")

    def test_concurrent_weighted_slot_reservation(self):
        from concurrent.futures import ThreadPoolExecutor
        def submit(key):
            try:
                self.jobs.submit(self.node.node,"true",request_id=key,
                                 experimental_profile="standard",memory_max_bytes=512*2**20)
            except RuntimeError as exc:
                self.assertEqual(str(exc),"experimental runtime capacity exhausted")
                return False
            return True
        with ThreadPoolExecutor(max_workers=3) as pool:
            accepted=list(pool.map(submit,("1"*32,"2"*32,"3"*32)))
        self.assertEqual(sorted(accepted),[False,True,True])
        with self.jobs.connection() as db:
            self.assertEqual(self.jobs.active_slots(db),4)

    def test_version_three_rejects_forged_memory_and_legacy_receipt(self):
        payload = {"operation":"submit_profile", "node":self.node.node, "request_id":"1"*32,
                   "command":"true", "profile":"standard", "runtime_seconds":300, "profile_version":3}
        for memory in (None, True, DEFAULT_MEMORY_BYTES, 2**30, -1):
            with self.subTest(memory=memory), self.assertRaises(ValueError):
                self.invoke({**payload, "memory_max_bytes":memory})
        with self.assertRaises(ValueError):
            self.invoke(payload)
        with self.assertRaises(ValueError):
            self.invoke({**payload, "profile_version":2, "memory_max_bytes":512*2**20})
        self.launch.assert_not_called()
        self.start("1"*32, "standard")
        with self.assertRaises(PermissionError):
            self.invoke({"operation":"result_profile", "node":self.node.node,
                         "request_id":"1"*32, "cursor":0, "profile_version":2, "runtime_seconds":300})
        with self.jobs.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "memory immutable"):
                db.execute("UPDATE job_runtime_profile SET memory_max_bytes=? WHERE id=?",
                           (DEFAULT_MEMORY_BYTES, "1"*32))
        with self.ledger.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "memory immutable"):
                db.execute("UPDATE request_runtime_profile SET memory_max_bytes=? WHERE request_id=?",
                           (DEFAULT_MEMORY_BYTES, "1"*32))

    def test_legacy_profile_receipt_recovered_without_renegotiation(self):
        from datetime import datetime, timedelta, timezone
        key = "5"*32
        self.ledger.reserve(request_id=key, node=self.node.node, command="true",
                            principal=self.principal, host_key_sha256=self.node.host_key_sha256,
                            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
                            profile="standard")
        self.relay.dispatch(key)
        self.assertIn("--property=MemoryMax=134217728", self.launch.call_args.args[0])
        self.finish(key)
        self.gateway_policy = self.node_policy = {}
        before = len(self.calls)
        self.assertEqual(self.start(key, "standard")["profile_version"], 2)
        self.assertEqual(len(self.calls), before)
        receipt = self.auth.result(principal=self.principal, request_id=key)
        self.assertEqual(receipt["status"], "succeeded")
        self.assertNotIn("memory_max_bytes", receipt)
        self.assertEqual(receipt["profile_version"], 2)

    def test_uncertain_dispatch_restart_and_correlated_recovery(self):
        key="5"*32
        self.mode="lost"
        self.assertEqual(self.start(key,"standard")["status"],"uncertain")
        self.assertEqual(self.launch.call_count,1)
        ledger=RequestLedger(self.ledger.path)
        relay=DormantRelay(ledger,self.transport,enabled=True)
        auth=AuthorizedExecution(ledger,None,relay,enabled=True)
        with patch.object(auth,"_current_eligibility"):
            self.assertEqual(auth.exec(principal=self.principal,request_id=key,node=self.node.node,
                             command="true",profile="standard")["status"],"uncertain")
        self.assertEqual(self.launch.call_count,1)
        self.finish(key)
        self.mode="wrong"
        self.assertFalse(auth.result(principal=self.principal,request_id=key)["result_available"])
        self.assertEqual(ledger.get(key)["state"],"uncertain")
        self.mode="wrong-memory"
        self.assertFalse(auth.result(principal=self.principal,request_id=key)["result_available"])
        self.assertEqual(ledger.get(key)["state"],"uncertain")
        self.mode=None
        self.assertEqual(auth.result(principal=self.principal,request_id=key)["status"],"succeeded")
        self.assertEqual(ledger.get(key)["state"],"succeeded")

    def test_atomic_capacity_and_legacy_sql_fences(self):
        self.start("6"*32,"extended")
        self.assertEqual(self.start("7"*32,"standard")["status"],"failed")
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            self.jobs.submit(self.node.node,"true",request_id="8"*32,
                             experimental_profile="extended")
        self.jobs.submit(self.node.node,"true",request_id="9"*32)
        with self.ledger.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"profile-aware receipt"):
                db.execute("UPDATE requests SET state='unknown' WHERE request_id=?",("6"*32,))
        with self.jobs.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"profile-aware executor"):
                db.execute("UPDATE jobs SET status='running' WHERE id=?",("6"*32,))

    def test_rejection_is_durable_and_not_retried(self):
        self.start("c"*32,"extended")
        key="d"*32
        response=self.start(key,"extended")
        self.assertEqual((response["status"],response["reason"]),("failed","capacity_or_admission"))
        self.assertEqual(self.ledger.get(key)["state"],"failed")
        with self.assertRaises(ValueError):
            self.jobs.row(key)
        before=len(self.calls)
        self.assertEqual(self.start(key,"extended"),response)
        receipt=self.auth.result(principal=self.principal,request_id=key)
        self.assertEqual((receipt["status"],receipt["reason"]),("failed","capacity_or_admission"))
        self.assertFalse(receipt["result_available"])
        self.assertEqual(self.auth.cancel(principal=self.principal,request_id=key),receipt)
        self.assertEqual(len(self.calls),before)
        self.assertEqual(self.launch.call_count,1)

    def test_signed_session_forwards_profile_without_scope_widening(self):
        from gway_remote.mcp_bridge_session import SessionBridgeDispatch
        from gway_remote.mcp_bridge_contract import validate_envelope
        from gway_remote.mcp_bearer_gateway import EXEC_TOOLS
        import time
        tool=next(t for t in EXEC_TOOLS if t["name"]=="node_exec")
        self.assertEqual(tool["inputSchema"]["properties"]["profile"]["enum"],["standard","extended","auto"])
        verifier=Mock()
        verifier.verify.side_effect=lambda token,required_scope: required_scope=="gway:execute"
        verifier.execution_principal.return_value=self.principal
        session=SessionBridgeDispatch(verifier=verifier,session_token="synthetic",
                    allowed_node=lambda token,node:node==self.node.node,
                    read_principal=lambda token:"read",execution=self.auth)
        now=int(time.time())
        envelope={"version":1,"request_id":"e"*32,"principal":self.principal,
                  "audience":self.node.node,"operation":"execution.start","scope":"gway:execute",
                  "issued_at":now,"expires_at":now+30,
                  "arguments":{"node":self.node.node,"command":"true","request_id":"f"*32,"profile":"standard"}}
        validate_envelope(envelope,audience=self.node.node,now=now)
        self.assertEqual(session(envelope)["runtime_seconds"],300)
        auto = dict(envelope["arguments"], profile="auto", min_runtime_seconds=61, min_memory_mib=128)
        self.assertEqual(session({**envelope, "arguments": auto})["profile"], "standard")
        with self.assertRaises(ValueError):
            session({**envelope, "arguments": dict(auto, min_memory_mib=False)})
        with self.assertRaises(PermissionError):
            session({**envelope,"principal":"b"*24})
        with self.assertRaises(ValueError):
            validate_envelope({**envelope,"scope":"gway:read"},audience=self.node.node,now=now)
        self.assertEqual(self.launch.call_count,1)

    def test_profile_details_are_durable_and_first_guard_wins(self):
        from gway_remote.watchtower_exec_failure_receipts import FailureReceipts
        key = "1"*32
        first = self.start(key, "extended")
        self.start("2"*32, "extended")
        rejected = self.auth.result(principal=self.principal, request_id="2"*32)
        self.assertEqual(rejected["admission_detail"], "weighted_slots_exhausted")
        with self.jobs.connection() as db:
            db.execute("INSERT INTO job_admission_gate VALUES (1,?)", ("gate",))
        second = self.start("3"*32, "extended")
        self.assertEqual(second["admission_detail"], "maintenance_admission_closed")
        before = len(self.calls)
        self.assertEqual(self.start(key, "extended")["request_id"], first["request_id"])
        self.assertEqual(self.start("3"*32, "extended"), second)
        self.assertEqual(len(self.calls), before)
        reopened = RequestLedger(self.ledger.path)
        diagnostic = FailureReceipts(reopened).inspect("3"*32, self.principal)
        self.assertEqual(diagnostic["admission_detail"], "maintenance_admission_closed")
        self.assertEqual(FailureReceipts(reopened).inspect("3"*32, "b"*24),
                         {"request_id":"3"*32,"status":"unknown"})
        self.assertEqual(DormantRelay(reopened, self.transport, enabled=True).result("3"*32)["admission_detail"],
                         "maintenance_admission_closed")
        self.assertEqual(self.auth.cancel(principal=self.principal, request_id="3"*32)["admission_detail"],
                         "maintenance_admission_closed")
        with self.assertRaises(ValueError):
            self.jobs.row("3"*32)
        self.assertEqual(self.launch.call_count, 1)

    def test_periodic_memory_and_history_guards_report_distinct_details(self):
        self.start("1"*32, "extended")
        with patch.object(w.Jobs, "_periodic_priority", return_value=True):
            # A two-slot standard request would hit weighted slots first.
            self.assertEqual(self.start("2"*32, "standard")["admission_detail"], "weighted_slots_exhausted")
        self.finish("1"*32)
        self.jobs.submit(self.node.node, "true", request_id="3"*32)
        with patch.object(w.Jobs, "_periodic_priority", return_value=True):
            self.assertEqual(self.start("4"*32, "extended")["admission_detail"], "periodic_probe_reserve")
        self.finish("3"*32)
        self.start("5"*32, "standard")
        with patch.object(w, "profile_memory_capacity", return_value=768*2**20):
            self.assertEqual(self.start("6"*32, "standard")["admission_detail"], "aggregate_memory_exhausted")
        self.finish("5"*32)
        with patch.object(w, "MAX_HISTORY", 0), patch.object(w, "MAX_TOMBSTONES", 0):
            self.assertEqual(self.start("7"*32, "standard")["admission_detail"], "history_capacity_exhausted")
        with patch.object(w, "memory_delegated", side_effect=[True, False]):
            self.assertEqual(self.start("8"*32, "standard")["admission_detail"], "memory_controller_unavailable")

    def test_negotiation_denial_visible_and_owned_without_reservation(self):
        from gway_remote.watchtower_exec_failure_receipts import FailureReceipts, ProfileNegotiationError
        from gway_remote.mcp_bridge_session import SessionBridgeDispatch
        from gway_remote.mcp_bearer_gateway import _visible_guidance
        from gway_remote.execution_health import guidance
        import time
        key = "d"*32
        self.node_policy.clear()
        with self.assertRaises(ProfileNegotiationError) as err:
            self.start(key, "extended")
        self.assertEqual(err.exception.stage, "node_profile_not_enabled")
        with self.assertRaises(ValueError):
            self.ledger.get(key)
        self.assertEqual(FailureReceipts(self.ledger).inspect(key, self.principal)["stage"], "node_profile_not_enabled")
        verifier = Mock()
        verifier.verify.return_value = True
        verifier.execution_principal.return_value = self.principal
        session = SessionBridgeDispatch(verifier=verifier, session_token="synthetic",
                    allowed_node=lambda token,node:node==self.node.node,
                    read_principal=lambda token:"read",execution=self.auth)
        envelope={"version":1,"request_id":"e"*32,"principal":self.principal,
                  "audience":self.node.node,"operation":"execution.start","scope":"gway:execute",
                  "issued_at":int(time.time()),"expires_at":int(time.time())+30,
                  "arguments":{"node":self.node.node,"command":"true","request_id":"f"*32,"profile":"extended"}}
        receipt = session(envelope)
        self.assertEqual(receipt["reason"], "node_profile_not_enabled")
        self.assertFalse(receipt["attempt_dispatched"])
        result = {"content":[{"type":"text","text":json.dumps(receipt)}],
                  "_meta":{"gway/recovery":guidance(receipt["reason"])}}
        _visible_guidance(result)
        del result["_meta"]
        self.assertEqual(json.loads(result["content"][0]["text"]), receipt)
        self.assertEqual(json.loads(result["content"][1]["text"])["gway/recovery"]["reason"],
                         "node_profile_not_enabled")
        self.assertEqual(self.launch.call_count, 0)

    def test_untrusted_or_legacy_admission_details(self):
        self.start("1"*32, "extended")
        original = self.transport.invoke.side_effect
        def altered(payload, **kw):
            reply = original(payload, **kw)
            if payload["operation"]=="submit_profile" and reply.get("status")=="rejected":
                if payload["request_id"]=="2"*32:
                    reply["admission_detail"]="arbitrary secret text"
                else:
                    reply.pop("admission_detail",None)
            return reply
        self.transport.invoke.side_effect = altered
        self.assertEqual(self.start("2"*32,"extended")["status"],"uncertain")
        self.assertIsNone(self.ledger.profile_rejection_detail("2"*32))
        old = self.start("3"*32,"extended")
        self.assertEqual(old["reason"],"capacity_or_admission")
        self.assertNotIn("admission_detail",old)
        self.assertNotIn("admission_detail",self.auth.result(principal=self.principal,request_id="3"*32))

    def test_verified_https_with_real_signed_bridge_and_durable_recovery(self):
        # Real loopback TLS and Unix bridge; all credentials/policies/node
        # transport are synthetic, and no installed port or service is used.
        import http.client
        import shutil
        import ssl
        import subprocess
        import threading
        from gway_remote.mcp_bearer_gateway import make_server
        from gway_remote.mcp_bridge_sessions import BridgeSessions
        from gway_remote.mcp_bridge_server import serve_managed_sessions
        if not shutil.which("openssl"):
            self.skipTest("openssl unavailable for ephemeral TLS fixture")
        cert=self.path/"cert.pem"
        key=self.path/"key.pem"
        subprocess.run(["openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256","-nodes",
            "-days","1","-subj","/CN=localhost","-addext","subjectAltName=IP:127.0.0.1",
            "-keyout",str(key),"-out",str(cert)],capture_output=True,check=True,timeout=5)
        registry=Mock()
        registry.verify.side_effect=lambda token,required_scope="gway:read": (
            token=="synthetic-execute" and required_scope in ("gway:read","gway:execute")
            or token=="synthetic-read" and required_scope=="gway:read")
        registry.execution_principal.return_value=self.principal
        sessions=BridgeSessions(verifier=registry,allowed_node=lambda token,node:node==self.node.node,
            read_principal=lambda token:"synthetic-read-principal",execution=self.auth)
        bridge_path=self.path/"bridge.sock"
        bridge_key=b"x"*32
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        trust=ssl.create_default_context(cafile=str(cert))
        trust.check_hostname=True
        with serve_managed_sessions(bridge_path,key=bridge_key,audience=self.node.node,sessions=sessions) as bridge:
            bt=threading.Thread(target=bridge.serve_forever,daemon=True)
            bt.start()
            try:
                with make_server(("127.0.0.1",0),registry,"http://127.0.0.1:1/mcp",
                    "synthetic-backend",execution=self.auth,bridge_sessions=sessions,
                    bridge_transport=(bridge_path,bridge_key)) as gateway:
                    gateway.socket=tls.wrap_socket(gateway.socket,server_side=True)
                    gt=threading.Thread(target=gateway.serve_forever,daemon=True)
                    gt.start()
                    try:
                        def call(name,args,token="synthetic-execute",method="tools/call"):
                            conn=http.client.HTTPSConnection("127.0.0.1",gateway.server_port,
                                                            context=trust,timeout=5)
                            headers={"Content-Type":"application/json",
                                     "Accept":"application/json",
                                     "MCP-Protocol-Version":"2025-03-26"}
                            if token is not None:
                                headers["Authorization"]="Bearer "+token
                            try:
                                conn.request("POST","/mcp",json.dumps({"jsonrpc":"2.0","id":1,
                                    "method":method,"params":{"name":name,"arguments":args} if method=="tools/call" else {}}),headers)
                                response=conn.getresponse()
                                raw=response.read()
                                return response.status,json.loads(raw) if raw else None
                            finally:
                                conn.close()
                        def result(name,args):
                            status,body=call(name,args)
                            self.assertEqual(status,200)
                            self.assertFalse(body["result"].get("isError"),body)
                            return json.loads(body["result"]["content"][0]["text"])
                        # Test actual authenticated discovery, not only the schema constant.
                        status,body=call(None,None,method="tools/list")
                        self.assertEqual(status,200)
                        tool=next(t for t in body["result"]["tools"] if t["name"]=="node_exec")
                        schema=tool["inputSchema"]
                        self.assertEqual(schema["properties"]["profile"]["enum"],["standard","extended","auto"])
                        self.assertEqual(set(schema["required"]),{"node","command","request_id"})
                        self.assertFalse(schema["additionalProperties"])
                        self.assertEqual(tool["securitySchemes"][0]["scopes"],["gway:execute"])
                        self.launch.assert_not_called()
                        args={"node":self.node.node,"command":"true","request_id":"2"*32,"profile":"extended"}
                        self.assertEqual(call("node_exec",args,token=None)[0],401)
                        status,body=call("node_exec",args,token="synthetic-read")
                        self.assertEqual(status,200)
                        self.assertTrue(body["result"]["isError"])
                        self.launch.assert_not_called()
                        self.mode="lost"
                        start=result("node_exec",args)
                        self.assertEqual((start["status"],start["runtime_seconds"]),("uncertain",900))
                        self.assertEqual(result("node_exec",args)["status"],"uncertain")
                        self.assertEqual(self.launch.call_count,1)
                        self.finish(args["request_id"])
                        self.mode=None
                        self.node_policy={}
                        self.gateway_policy={}
                        receipt=result("node_result",{"request_id":args["request_id"]})
                        self.assertEqual((receipt["status"],receipt["runtime_seconds"]),("succeeded",900))
                        self.assertEqual(result("node_cancel",{"request_id":args["request_id"]})["status"],"succeeded")
                        self.assertEqual(self.ledger.get(args["request_id"])["state"],"succeeded")
                        # Simulate a gateway restart after persisting a
                        # reservation but before ever claiming its dispatch.
                        from datetime import datetime,timezone,timedelta
                        expired={**args,"request_id":"3"*32,"profile":"standard"}
                        self.ledger.reserve(request_id=expired["request_id"],node=self.node.node,
                            command="true",principal=self.principal,
                            host_key_sha256=self.node.host_key_sha256,
                            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=60)).isoformat(),
                            profile="standard")
                        with self.ledger.connection() as db:
                            db.execute("UPDATE requests SET expires_at=? WHERE request_id=?",
                                ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),expired["request_id"]))
                        before=len(self.calls)
                        receipt=result("node_result",{"request_id":expired["request_id"]})
                        self.assertEqual((receipt["status"],receipt["reason"]),("failed","dispatch_deadline_exhausted"))
                        self.assertFalse(receipt["result_available"])
                        self.assertEqual(result("node_exec",expired)["reason"],receipt["reason"])
                        self.assertEqual(result("node_cancel",{"request_id":expired["request_id"]}),receipt)
                        self.assertEqual(len(self.calls),before)
                        self.assertEqual(self.launch.call_count,1)
                        self.gateway_policy = dict(EXPERIMENTAL_RUNTIME_PROFILES)
                        self.node_policy = dict(EXPERIMENTAL_RUNTIME_PROFILES)
                        automatic = dict(args, request_id="4"*32, profile="auto",
                                         min_runtime_seconds=61, min_memory_mib=128)
                        self.assertEqual(result("node_exec", automatic)["profile"], "standard")
                        self.assertEqual(self.launch.call_count, 2)
                        # The connector renders text blocks even when _meta is stripped.
                        blocked = dict(args, request_id="5"*32, profile="extended")
                        status, body = call("node_exec", blocked)
                        self.assertEqual(status, 200)
                        visible = body["result"]["content"]
                        self.assertEqual(json.loads(visible[0]["text"])["admission_detail"], "weighted_slots_exhausted")
                        self.assertEqual(json.loads(visible[1]["text"])["gway/recovery"]["reason"], "weighted_slots_exhausted")
                        self.assertEqual(result("node_result", {"request_id":blocked["request_id"]})["admission_detail"],
                                         "weighted_slots_exhausted")
                        self.assertEqual(result("node_exec_diagnostic", {"request_id":blocked["request_id"]})["admission_detail"],
                                         "weighted_slots_exhausted")
                        self.node_policy.clear()
                        unavailable = dict(args, request_id="6"*32, profile="extended")
                        status, body = call("node_exec", unavailable)
                        self.assertEqual(status, 200)
                        visible = body["result"]["content"]
                        self.assertEqual(json.loads(visible[0]["text"])["reason"], "node_profile_not_enabled")
                        self.assertEqual(json.loads(visible[1]["text"])["gway/recovery"]["reason"], "node_profile_not_enabled")
                        self.assertEqual(result("node_exec_diagnostic", {"request_id":unavailable["request_id"]})["stage"],
                                         "node_profile_not_enabled")
                        self.assertEqual(self.launch.call_count, 2)
                        self.assertEqual(sessions.sessions,{})
                    finally:
                        gateway.shutdown()
                        gt.join(timeout=3)
            finally:
                bridge.shutdown()
                bt.join(timeout=3)

    def test_profile_rpc_timeout_independent_of_budget(self):
        from gway_remote.watchtower_exec_transport import SSHTransport
        pinned=SimpleNamespace(node=self.node.node, known_hosts="/synthetic/hosts",
            ssh_host_alias=self.node.node, identity_file="/synthetic/key",
            remote_user="gway-relay",wireguard_address="10.0.0.1")
        def runner(argv,**kw):
            self.assertEqual(kw["timeout"],15)
            payload=json.loads(kw["input"])
            return SimpleNamespace(stdout=json.dumps({"node":payload["node"],
                       "request_id":payload["request_id"]}).encode())
        transport=SSHTransport(pinned,run=runner)
        common={"node":self.node.node,"request_id":"a"*32}
        transport.invoke({**common,"operation":"runtime_profiles"})
        import time
        with self.assertRaises(OSError):
            transport.invoke({**common,"operation":"runtime_profiles"},deadline=time.monotonic()-1)
        calls=[]
        def limited_runner(argv,**kw):
            calls.append(kw["timeout"])
            payload=json.loads(kw["input"])
            return SimpleNamespace(stdout=json.dumps({"node":payload["node"],
                       "request_id":payload["request_id"]}).encode())
        limited=SSHTransport(pinned,run=limited_runner)
        limited.invoke({**common,"operation":"runtime_profiles"},deadline=time.monotonic()+2)
        self.assertGreater(calls[0],0)
        self.assertLessEqual(calls[0],2)
        for profile,budget in (("standard",300),("extended",900)):
            fields={**common,"profile_version":2,"runtime_seconds":budget}
            transport.invoke({**fields,"operation":"submit_profile","profile":profile,"command":"true"})
            transport.invoke({**fields,"operation":"result_profile","cursor":0})
            transport.invoke({**fields,"operation":"cancel_profile"})

    def test_expired_profile_deadline_does_not_submit(self):
        import time
        key="0"*32
        with self.assertRaises(PermissionError):
            self.auth.exec(principal=self.principal,request_id=key,node=self.node.node,
                command="true",profile="standard",_profile_deadline=time.monotonic()-1)
        self.assertEqual(self.calls,[])
        self.launch.assert_not_called()
        with self.assertRaises(ValueError):
            self.ledger.get(key)

    def test_expiry_after_negotiation_before_dispatch_keeps_receipt(self):
        import time
        key="0"*32
        original=self.ledger.reserve
        with patch.object(self.ledger,"reserve",side_effect=lambda **kw:original(**kw)):
            with patch("gway_remote.watchtower_exec_transport.time.monotonic",
                       return_value=0):
                # Call the actual relay on a durably reserved ID with an
                # already-expired absolute deadline.
                from datetime import datetime,timezone,timedelta
                self.ledger.reserve(request_id=key,node=self.node.node,command="true",
                    principal=self.principal,host_key_sha256=self.node.host_key_sha256,
                    expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
                    profile="extended")
                receipt=self.relay.dispatch(key,deadline=-1)
        self.assertEqual(receipt,{"status":"failed","reason":"dispatch_deadline_exhausted"})
        reopened=RequestLedger(self.ledger.path)
        self.assertEqual(reopened.get(key)["state"],"failed")
        self.assertEqual(reopened.profile_rejection(key),"dispatch_deadline_exhausted")
        self.assertEqual(self.start(key,"extended")["status"],"failed")
        receipt=self.auth.result(principal=self.principal,request_id=key)
        self.assertEqual((receipt["status"],receipt["reason"]),("failed","dispatch_deadline_exhausted"))
        self.assertFalse(receipt["result_available"])
        self.assertEqual(self.auth.cancel(principal=self.principal,request_id=key),receipt)
        self.assertEqual(self.calls,[])
        self.launch.assert_not_called()

    def test_restart_wall_expiry_only_closes_unclaimed_reservation(self):
        from datetime import datetime,timezone,timedelta
        from concurrent.futures import ThreadPoolExecutor
        for key,claimed in (("0"*32,False),("1"*32,True)):
            self.ledger.reserve(request_id=key,node=self.node.node,command="true",
                principal=self.principal,host_key_sha256=self.node.host_key_sha256,
                expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
                profile="standard")
            if claimed:
                self.assertTrue(self.ledger.claim_dispatch(key,profile="standard"))
                self.ledger.mark_dispatched(key,confirmed=False)
            with self.ledger.connection() as db:
                db.execute("UPDATE requests SET expires_at=? WHERE request_id=?",
                    ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),key))
            reopened=RequestLedger(self.ledger.path)
            with ThreadPoolExecutor(max_workers=3) as pool:
                outcomes=list(pool.map(lambda _:reopened.expire_profile_reservation(key),range(3)))
            self.assertEqual(sum(outcomes),int(not claimed))
            self.assertEqual(reopened.get(key)["state"],"uncertain" if claimed else "failed")
            self.assertEqual(reopened.profile_rejection(key),None if claimed else "dispatch_deadline_exhausted")
            self.assertFalse(reopened.claim_dispatch(key,profile="standard"))
        self.assertEqual(self.calls,[])

    def test_expiry_races_dispatch_claim(self):
        from datetime import datetime,timezone,timedelta
        from concurrent.futures import ThreadPoolExecutor
        key="0"*32
        self.ledger.reserve(request_id=key,node=self.node.node,command="true",
            principal=self.principal,host_key_sha256=self.node.host_key_sha256,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
            profile="standard")
        with ThreadPoolExecutor(max_workers=2) as pool:
            expire=pool.submit(self.ledger.expire_profile_reservation,key,deadline=-1)
            claim=pool.submit(self.ledger.claim_dispatch,key,profile="standard")
            self.assertNotEqual(expire.result(),claim.result())
        state=self.ledger.get(key)["state"]
        self.assertIn(state,("dispatching","failed"))
        self.assertEqual(self.ledger.profile_rejection(key),
            "dispatch_deadline_exhausted" if state=="failed" else None)

    def test_extended_limit_with_spare_capacity_and_single_slot(self):
        self.start("a"*32,"extended")
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            self.jobs.submit(self.node.node,"true",request_id="b"*32,
                             experimental_profile="extended")
        single=w.Jobs(self.path/"single.sqlite3",max_active=1)
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            single.submit(self.node.node,"true",experimental_profile="standard",execute=Mock())


class ProfilePolicy981(unittest.TestCase):
    def test_absent_policy_and_symlink_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            self.assertEqual(real_policy("gway-001",path=root/"missing"),{})
            self.assertEqual(real_policy("ocpp-abb-1",path=root/"missing"),{})
            path=root/"policy"
            path.write_text('{"nodes":{"gway-001":["standard"]}}')
            path.chmod(0o666)
            with self.assertRaises(PermissionError):
                real_policy("gway-001",path=path)
            link=root/"link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                real_policy("gway-001",path=link)
            path.chmod(0o644)
            if os.getuid()==0:
                self.assertEqual(real_policy("gway-001",path=path),{"standard":300})
            else:
                with self.assertRaises(PermissionError):
                    real_policy("gway-001",path=path)



if __name__=="__main__":
    unittest.main()


class MemoryPreflight1124(unittest.TestCase):
    def test_root_and_selected_manager_must_both_support_memory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(w, "CGROUP_ROOT", Path(tmp)), patch.object(w, "_cgroup_identity"):
            uid = os.geteuid()
            manager = Path(tmp) / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service"
            self.assertFalse(w.memory_delegated())
            manager.mkdir(parents=True)
            control = manager / "cgroup.subtree_control"
            control.touch(mode=0o600)
            for root, user, expected in (("cpu", "memory", False), ("memory", "cpu", False),
                                         ("cpu memory", "memory", True)):
                (Path(tmp) / "cgroup.controllers").write_text(root)
                (manager / "cgroup.controllers").write_text(user)
                self.assertEqual(w.memory_delegated(), expected)
            control.chmod(0o400)
            self.assertFalse(w.memory_delegated())

    def test_registration_guidance(self):
        from gway_remote.execution_health import readiness, guidance
        for registered, verified, action in ((False, False, "inspect_node_registration"),
                                             (True, False, "verify_node_identity"),
                                             (True, True, "inspect_execution_eligibility")):
            detail = readiness(dict(node="gway-001", registered=registered, identity_verified=verified), None)
            self.assertEqual(detail["recommended_action"], action)
        self.assertIs(guidance("capacity_exhausted")["dispatched"], False)
