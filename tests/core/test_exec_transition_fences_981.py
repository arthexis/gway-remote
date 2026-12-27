"""Durable transition tests: private ledgers and synthetic operator only."""
import importlib.util
import io
import json
from contextlib import redirect_stdout
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from unittest.mock import patch

from gway_remote.node_exec_worker import Jobs
from gway_remote.watchtower_exec_transport import RequestLedger

ROOT=Path(__file__).resolve().parents[2]
SPEC=importlib.util.spec_from_file_location("identity_transition",ROOT/"scripts/executor-identity-transition.py")
identity=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(identity)


class TransitionFences981(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.token="a"*32
        self.ledger=RequestLedger(self.root/"requests.sqlite3")

    def reserve(self,key,profile=None, memory_max_bytes=None):
        return self.ledger.reserve(request_id=key,node="gway-001",command="true",
            principal="synthetic",host_key_sha256="b"*64,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
            profile=profile, memory_max_bytes=memory_max_bytes)

    def test_gateway_freeze_blocks_legacy_insert_and_claim_preserves_receipts(self):
        key="1"*32
        self.reserve(key)
        before=self.ledger.get(key)
        self.ledger.freeze_for_legacy_transition(self.token)
        reopened=RequestLedger(self.ledger.path)
        with self.assertRaisesRegex(sqlite3.IntegrityError,"gateway admission closed"):
            self.reserve("2"*32)
        with self.assertRaisesRegex(sqlite3.IntegrityError,"gateway dispatch closed"):
            reopened.claim_dispatch(key)
        with self.assertRaisesRegex(RuntimeError,"ownership mismatch"):
            reopened.thaw_admission("c"*32)
        self.assertEqual(reopened.get(key),before)
        reopened.thaw_admission(self.token)
        self.assertTrue(reopened.claim_dispatch(key))
        reopened.mark_dispatched(key,confirmed=False)
        reopened.record_result_state(key,"succeeded")

    def test_preflight_refuses_profile_history_or_claim_without_leaving_new_fence(self):
        key="1"*32
        self.reserve(key)
        self.assertTrue(self.ledger.claim_dispatch(key))
        from gway_remote.watchtower_exec_update_gate import failure_report
        with self.assertRaisesRegex(RuntimeError,"evidence incomplete") as blocked:
            self.ledger.freeze_for_legacy_transition(self.token)
        self.assertEqual(failure_report(blocked.exception), {
            "schema": "watchtower-gate-failure/v1", "reason": "drain_blocked",
            "dispatching": 1, "profile_bindings": 0, "periodic_inflight": 0,
        })
        self.ledger.mark_dispatched(key,confirmed=False)
        self.ledger.record_result_state(key,"succeeded")
        self.reserve("2"*32,"extended")
        with self.assertRaisesRegex(RuntimeError,"evidence incomplete") as blocked:
            self.ledger.freeze_for_legacy_transition(self.token)
        self.assertEqual(failure_report(blocked.exception)["profile_bindings"], 1)
        with self.ledger.connection() as db:
            self.assertIsNone(db.execute("SELECT token FROM request_admission_gate").fetchone())

    def test_profile_aware_transition_retains_history_and_rejects_live_binding(self):
        from gway_remote.watchtower_exec_transport import LegacyTransitionBlocked
        from gway_remote.watchtower_exec_update_gate import transition_all
        key = "7"*32
        self.reserve(key, "standard")
        with self.assertRaises(LegacyTransitionBlocked):
            transition_all(self.ledger, {}, "freeze", self.token, profile_aware=True)
        self.ledger.claim_dispatch(key, profile="standard")
        self.ledger.mark_dispatched(key, confirmed=False)
        self.ledger.record_result_state(key, "succeeded", profile="standard")
        with self.ledger.read_connection() as db:
            before = [tuple(r) for r in db.execute("SELECT * FROM request_runtime_profile")]
        receipt = self.ledger.get(key)
        with self.assertRaises(LegacyTransitionBlocked):
            self.ledger.freeze_for_legacy_transition(self.token)
        report = transition_all(self.ledger, {}, "freeze", self.token, profile_aware=True)
        self.assertTrue(report["profile_rollback_ready"])
        self.assertFalse(report["legacy_rollback_ready"])
        self.assertEqual(report["profile_bindings"], 1)
        self.assertTrue(transition_all(self.ledger, {}, "status", self.token,
                                       profile_aware=True)["profile_rollback_ready"])
        transition_all(self.ledger, {}, "thaw", self.token, profile_aware=True)
        self.assertEqual(self.ledger.get(key), receipt)
        with self.ledger.read_connection() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM request_runtime_profile")], before)


    def test_forward_memory_retains_old_uncertain_v2_without_replay(self):
        from gway_remote.watchtower_exec_transport import LegacyTransitionBlocked
        from gway_remote.watchtower_exec_update_gate import transition_all
        key = "6"*32
        self.reserve(key, "standard")
        self.ledger.claim_dispatch(key, profile="standard")
        self.ledger.mark_dispatched(key, confirmed=False)
        with self.assertRaises(LegacyTransitionBlocked):
            transition_all(self.ledger, {}, "freeze", self.token,
                           profile_aware=True, memory_forward=True)
        old = (datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        with self.ledger.connection() as db:
            db.execute("UPDATE requests SET expires_at=?,updated_at=? WHERE request_id=?", (old,old,key))
        before = self.ledger.get(key)
        binding = self.ledger.profile_binding(key)
        with self.assertRaises(LegacyTransitionBlocked):
            self.ledger.freeze_for_legacy_transition(self.token, profile_aware=True)
        report = transition_all(self.ledger, {}, "freeze", self.token,
                                profile_aware=True, memory_forward=True)
        self.assertTrue(report["memory_forward_ready"])
        self.assertFalse(report["profile_rollback_ready"])
        self.assertEqual(report["uncertain_v2_preserved"], 1)
        self.assertFalse(self.ledger.claim_dispatch(key, profile="standard"))
        with self.assertRaisesRegex(RuntimeError, "evidence incomplete"):
            self.ledger.thaw_admission(self.token, profile_aware=True)
        transition_all(self.ledger, {}, "thaw", self.token,
                       profile_aware=True, memory_forward=True)
        self.assertEqual(self.ledger.get(key), before)
        self.assertEqual(self.ledger.profile_binding(key), binding)
        self.assertFalse(self.ledger.claim_dispatch(key, profile="standard"))
        self.ledger.record_result_state(key, "failed", profile="standard")
        self.assertEqual(self.ledger.get(key)["state"], "failed")

    def test_forward_memory_refuses_invalid_uncertain(self):
        from gway_remote.watchtower_exec_transport import LegacyTransitionBlocked
        key = "6"*32
        self.reserve(key, "standard")
        self.ledger.claim_dispatch(key, profile="standard")
        self.ledger.mark_dispatched(key, confirmed=False)
        old = (datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        with self.ledger.connection() as db:
            db.execute("UPDATE requests SET expires_at=?,updated_at=?,command_sha256=? WHERE request_id=?",
                       (old,old,"0"*64,key))
        with self.assertRaises(LegacyTransitionBlocked):
            self.ledger.freeze_for_legacy_transition(self.token, profile_aware=True, memory_forward=True)
        self.assertFalse(self.ledger.transition_owner_status(self.token)["frozen"])

    def test_periodic_claims_and_auxiliary_reservations_share_transition(self):
        from gway_remote import agentops_coordination as c
        from gway_remote import periodic_execution_health as p
        from gway_remote.watchtower_exec_update_gate import failure_report, transition_all
        aux=c.Ledger(self.root/"coord.sqlite3",epoch="e"*32,members=["gway-001"])
        aux.initialize([])
        node="gway-001"
        row={"repo":"a"*64,"identity":"b"*64,"token":"c"*32,"state":"pending"}
        self.assertEqual(aux.resolve(node,row)["state"],"reserved")
        owner=transition_all(self.ledger,{"coordination":aux},"owner",self.token)
        self.assertEqual(owner["auxiliary_not_ready"], ["coordination"])
        self.assertFalse(owner["frozen"])
        self.assertFalse(self.ledger.transition_owner_status(self.token)["frozen"])
        from gway_remote.periodic_health_contract import current_slot
        slot=current_slot()
        self.assertTrue(p.claim(self.ledger,node,slot,"b"*64))
        with self.assertRaisesRegex(RuntimeError,"evidence incomplete") as blocked:
            transition_all(self.ledger,{},"freeze",self.token)
        self.assertEqual(failure_report(blocked.exception)["periodic_inflight"], 1)
        p.record(self.ledger,node,slot,"b"*64,"succeeded")
        # Busy auxiliary no longer closes primary execution admission.
        with self.assertRaises(ValueError) as blocked:
            transition_all(self.ledger,{"coordination":aux},"freeze",self.token)
        self.assertEqual(failure_report(blocked.exception)["reason"], "auxiliary_freeze_failed")
        self.assertFalse(self.ledger.transition_owner_status(self.token)["frozen"])
        self.assertFalse(aux.transition_gate("owner",self.token)["frozen"])
        aux.resolve(node,{**row,"state":"terminal"})
        report=transition_all(self.ledger,{"coordination":aux},"freeze",self.token)
        self.assertEqual(report["auxiliary"],["coordination"])
        self.assertTrue(report["legacy_rollback_ready"])
        with self.assertRaisesRegex(sqlite3.IntegrityError,"coordination admission closed"):
            aux.resolve(node,{**row,"identity":"d"*64})
        self.assertTrue(transition_all(self.ledger,{"coordination":aux},"owner",self.token)["frozen"])
        transition_all(self.ledger,{"coordination":aux},"thaw",self.token)
        self.assertFalse(transition_all(self.ledger,{"coordination":aux},"owner",self.token)["frozen"])
        self.assertTrue(p.claim(self.ledger,node,slot+1,"b"*64))
        self.assertEqual(aux.resolve(node,{**row,"identity":"d"*64})["state"],"reserved")

    def test_partial_auxiliary_acquisition_never_fences_gateway(self):
        from gway_remote import agentops_coordination as c
        from gway_remote.watchtower_exec_update_gate import AuxiliaryFreezeError, transition_all
        first=c.Ledger(self.root/"first.sqlite3",epoch="e"*32,members=["gway-001"])
        second=c.Ledger(self.root/"second.sqlite3",epoch="f"*32,members=["gway-001"])
        first.initialize([])
        second.initialize([])
        row={"repo":"a"*64,"identity":"b"*64,"token":"c"*32,"state":"pending"}
        second.resolve("gway-001",row)
        auxiliaries={"coordination":first,"coordination_canary":second}
        with self.assertRaises(AuxiliaryFreezeError):
            transition_all(self.ledger,auxiliaries,"freeze",self.token)
        self.assertFalse(self.ledger.transition_owner_status(self.token)["frozen"])
        self.assertTrue(first.transition_gate("owner",self.token)["frozen"])
        self.assertFalse(second.transition_gate("owner",self.token)["frozen"])
        # Simulate root stager's proven-original compensation. The active
        # reservation in the unowned auxiliary is not altered.
        transition_all(self.ledger,auxiliaries,"thaw",self.token)
        self.assertFalse(transition_all(self.ledger,auxiliaries,"owner",self.token)["frozen"])
        self.assertEqual(second.counts(),{"reserved":1})

    def test_primary_rejection_after_auxiliary_acquisition_preserves_receipts(self):
        from gway_remote import agentops_coordination as c
        from gway_remote.watchtower_exec_transport import LegacyTransitionBlocked
        from gway_remote.watchtower_exec_update_gate import transition_all
        aux=c.Ledger(self.root/"coord.sqlite3",epoch="e"*32,members=["gway-001"])
        aux.initialize([])
        key="1"*32
        self.reserve(key)
        self.assertTrue(self.ledger.claim_dispatch(key))
        before=self.ledger.get(key)
        with self.assertRaises(LegacyTransitionBlocked):
            transition_all(self.ledger,{"coordination":aux},"freeze",self.token)
        self.assertFalse(self.ledger.transition_owner_status(self.token)["frozen"])
        self.assertTrue(aux.transition_gate("owner",self.token)["frozen"])
        transition_all(self.ledger,{"coordination":aux},"thaw",self.token)
        self.assertFalse(aux.transition_gate("owner",self.token)["frozen"])
        self.assertEqual(self.ledger.get(key),before)

    def test_gate_entrypoint_uses_nonzero_safe_report_on_unexpected_errors(self):
        from gway_remote import watchtower_exec_update_gate as gate
        busy = sqlite3.OperationalError("private SQL and paths")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        errors = [
            (ValueError(self.token), "helper_error"),
            (PermissionError(self.token), "permission_denied"),
            (busy, "ledger_busy"),
            (sqlite3.DatabaseError(self.token), "ledger_error"),
        ]
        for exc, reason in errors:
            with self.subTest(reason=reason), patch("sys.argv", ["gate", "freeze", self.token]):
                out = io.StringIO()
                with patch.object(gate, "run_operation", side_effect=exc), redirect_stdout(out):
                    with self.assertRaises(SystemExit) as failure:
                        gate.main()
                self.assertEqual(failure.exception.code, 78)
                self.assertEqual(json.loads(out.getvalue()), {
                    "schema": "watchtower-gate-failure/v1", "reason": reason,
                })

    def test_conflicting_owner_remains_installed_and_is_not_disclosed(self):
        from gway_remote.watchtower_exec_update_gate import failure_report
        self.ledger.freeze_for_legacy_transition(self.token)
        with self.assertRaisesRegex(RuntimeError, "already frozen") as blocked:
            self.ledger.freeze_for_legacy_transition("c"*32)
        self.assertEqual(failure_report(blocked.exception), {
            "schema": "watchtower-gate-failure/v1", "reason": "owner_mismatch",
        })
        self.assertTrue(self.ledger.transition_owner_status(self.token)["frozen"])

    def test_historical_periodic_uncertainty_is_not_erased(self):
        from gway_remote import periodic_execution_health as p
        from gway_remote.periodic_health_contract import current_slot, NODE_RETENTION
        # Keep the cutoff fixed during the two probes, even at a five-minute rollover.
        clock = self.enterContext(patch("gway_remote.periodic_health_contract.current_slot",
                                        return_value=current_slot()))
        slot = clock.return_value - NODE_RETENTION - 2
        self.assertTrue(p.claim(self.ledger, "gway-001", slot, "b"*64))
        with self.ledger.connection() as db:
            before = tuple(db.execute("SELECT * FROM periodic_health_receipts").fetchone())
        self.assertTrue(self.ledger.freeze_for_legacy_transition(self.token)["legacy_rollback_ready"])
        self.ledger.thaw_admission(self.token)
        with self.ledger.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM periodic_health_receipts").fetchone()), before)
        self.assertFalse(p.claim(self.ledger, "gway-001", slot, "b"*64))
        # Even the extra boundary slot is conservatively treated as live.
        self.assertTrue(p.claim(self.ledger, "gway-001", slot + 1, "b"*64))
        with self.assertRaisesRegex(RuntimeError, "evidence incomplete"):
            self.ledger.freeze_for_legacy_transition(self.token)
        # In the next slot the same receipt is historical, but remains recorded.
        clock.return_value += 1
        self.assertTrue(self.ledger.freeze_for_legacy_transition(self.token)["legacy_rollback_ready"])
        with self.ledger.connection() as db:
            rows = db.execute("SELECT slot, state FROM periodic_health_receipts ORDER BY slot")
            self.assertEqual([tuple(row) for row in rows],
                             [(slot, "uncertain"), (slot + 1, "uncertain")])

    def test_abandoned_claim_recovery_preserves_bindings_and_new_claims(self):
        from types import SimpleNamespace
        from gway_remote.watchtower_exec_update_gate import reconcile_abandoned
        from unittest.mock import Mock
        keys = ["1"*32, "2"*32, "3"*32, "4"*32]
        for key in keys:
            self.reserve(key)
            self.assertTrue(self.ledger.claim_dispatch(key))
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        with self.ledger.connection() as db:
            db.executemany("UPDATE requests SET updated_at=?,expires_at=? WHERE request_id=?",
                           [(old, old, key) for key in keys[:3]])
        before = {key: self.ledger.get(key) for key in keys}
        def invoke(payload):
            self.assertEqual(payload["operation"], "result")
            rid = payload["request_id"]
            if rid == keys[1]:
                raise OSError("no receipt")
            if rid == keys[2]:
                return {"node": "gway-001", "request_id": keys[3], "status": "succeeded"}
            return {"node": "gway-001", "request_id": rid, "status": "succeeded",
                    "stdout": "not included in report"}
        transport = SimpleNamespace(node=SimpleNamespace(node="gway-001", host_key_sha256="b"*64),
                                    invoke=Mock(side_effect=invoke))
        execution = SimpleNamespace(ledger=self.ledger, relay=SimpleNamespace(transport=transport),
                                    _current_eligibility=Mock())
        report = reconcile_abandoned(execution, cutoff)
        self.assertEqual(report, {"reconciled": {"succeeded": 1, "uncertain": 2},
                                  "remaining_dispatching": 1})
        self.assertEqual(transport.invoke.call_count, 3)
        for key, expected in zip(keys, ("succeeded", "uncertain", "uncertain", "dispatching")):
            after = self.ledger.get(key)
            self.assertEqual(after["state"], expected)
            self.assertEqual({k:v for k,v in after.items() if k not in ("state", "updated_at")},
                             {k:v for k,v in before[key].items() if k not in ("state", "updated_at")})
            self.assertFalse(self.ledger.claim_dispatch(key))
        with self.assertRaisesRegex(RuntimeError, "evidence incomplete"):
            self.ledger.freeze_for_legacy_transition(self.token)
        self.ledger.mark_dispatched(keys[3], confirmed=False)
        self.assertTrue(self.ledger.freeze_for_legacy_transition(self.token)["legacy_rollback_ready"])
        self.ledger.thaw_admission(self.token)

    def test_abandoned_profile_recovery_requires_exact_bound_receipts(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gway_remote.watchtower_exec_update_gate import reconcile_abandoned
        keys = [str(i)*32 for i in range(1,8)]
        profiles = [None,"standard","extended","extended","standard","standard","extended"]
        for index,(key,profile) in enumerate(zip(keys,profiles)):
            self.reserve(key,profile, memory_max_bytes=512*2**20 if index==1 else None)
            self.assertTrue(self.ledger.claim_dispatch(key,profile=profile))
        old=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
        cutoff=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
        with self.ledger.connection() as db:
            db.executemany("UPDATE requests SET updated_at=?,expires_at=? WHERE request_id=?",
                           [(old,old,key) for key in keys[:-1]])
        before={key:self.ledger.get(key) for key in keys}
        def invoke(payload):
            rid=payload["request_id"]
            i=keys.index(rid)
            data={"node":"gway-001","request_id":rid,"status":"succeeded"}
            if i==0:
                self.assertEqual(payload["operation"],"result")
                return data
            self.assertEqual(payload["operation"],"result_profile")
            budget=300 if profiles[i]=="standard" else 900
            self.assertEqual(payload["runtime_seconds"],budget)
            version = 3 if i==1 else 2
            self.assertEqual(payload["profile_version"],version)
            data.update(profile_version=version,runtime_seconds=budget)
            if i==1:
                self.assertEqual(payload["memory_max_bytes"],512*2**20)
                data["memory_max_bytes"]=512*2**20
            if i==2: data["runtime_seconds"]=300
            if i==3: data["status"]="unknown"
            if i==4: raise OSError("lost receipt")
            if i==5:
                # Concurrent authoritative receipt wins, never overwritten.
                self.ledger.record_result_state(rid,"cancelled",profile="standard")
            return data
        transport=SimpleNamespace(node=SimpleNamespace(node="gway-001",host_key_sha256="b"*64),
                                  invoke=Mock(side_effect=invoke))
        execution=SimpleNamespace(ledger=self.ledger,relay=SimpleNamespace(transport=transport),
                                  _current_eligibility=Mock())
        report=reconcile_abandoned(execution,cutoff)
        self.assertEqual(report,{"reconciled":{"succeeded":2,"uncertain":3,"concurrently_reconciled":1},
                                 "remaining_dispatching":1})
        self.assertEqual(transport.invoke.call_count,6)
        for key,profile,state in zip(keys,profiles,("succeeded","succeeded","uncertain","uncertain",
                                                   "uncertain","cancelled","dispatching")):
            after=self.ledger.get(key)
            self.assertEqual(after["state"],state)
            self.assertEqual({k:v for k,v in after.items() if k not in ("state","updated_at")},
                             {k:v for k,v in before[key].items() if k not in ("state","updated_at")})
            self.assertFalse(self.ledger.claim_dispatch(key,profile=profile))
        with self.ledger.connection() as db:
            self.assertEqual(db.execute("SELECT sum(dispatch_allowed) FROM request_runtime_profile").fetchone()[0],0)
        with self.assertRaisesRegex(RuntimeError,"evidence incomplete"):
            self.ledger.freeze_for_legacy_transition(self.token,profile_aware=True)

    def test_freeze_and_claim_are_serialized(self):
        key="3"*32
        self.reserve(key)
        def freeze():
            try:
                self.ledger.freeze_for_legacy_transition(self.token)
                return True
            except RuntimeError:
                return False
        def claim():
            try:
                return self.ledger.claim_dispatch(key)
            except sqlite3.IntegrityError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(freeze)
            b=pool.submit(claim)
            self.assertNotEqual(a.result(),b.result())

    def test_identity_cutover_and_rollback_retain_inactive_fence(self):
        for rollback in (False,True):
            with self.subTest(rollback=rollback), tempfile.TemporaryDirectory(dir=self.root) as d:
                root=Path(d)
                accounts={}
                for name in ("previous","target"):
                    home=root/name
                    home.mkdir(mode=0o700)
                    accounts[name]=Jobs(home/"jobs.sqlite3",max_active=1)
                selected=["previous"]
                tx=identity.Transition(root)
                tx.expected_uid=os.geteuid()
                def call(user,op,token):
                    jobs=accounts[user]
                    if op=="inspect":
                        if not jobs.identity_history_empty():
                            raise RuntimeError("retained receipts")
                    elif op=="freeze":
                        jobs.freeze_empty_identity(token)
                    elif op=="status":
                        self.assertTrue(jobs.identity_transition_status(token)["empty_identity_ledger"])
                    elif op=="units":
                        self.assertEqual(user,selected[0])
                    elif op=="thaw":
                        self.assertEqual(user,selected[0])
                        jobs.thaw_admission(token)
                    else:
                        self.fail(op)
                tx.call=call
                with patch.object(identity,"selected_user",side_effect=lambda:selected[0]),patch.object(identity,"validated_account"),patch("gway_remote.node_exec_identity.validated_account"):
                    token=tx.begin("target")
                    self.assertEqual(tx.read()["phase"],"pending")
                    for j in accounts.values():
                        with j.connection() as db:
                            with self.assertRaisesRegex(sqlite3.IntegrityError,"admission closed"):
                                db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES ('x','gway-001','true','queued','now')")
                    selected[0]="previous" if rollback else "target"
                    tx.finish(token,rollback=rollback)
                    self.assertEqual(tx.read()["phase"],"rolled_back" if rollback else "complete")
                    self.assertEqual(tx.begin(selected[0]),"unchanged")
                    inactive="target" if rollback else "previous"
                    self.assertTrue(accounts[inactive].identity_transition_status(token)["empty_identity_ledger"])
                    with accounts[selected[0]].connection() as db:
                        self.assertIsNone(db.execute("SELECT token FROM job_admission_gate").fetchone())
                    with self.assertRaisesRegex(RuntimeError,"explicit operator review"):
                        tx.begin(inactive)

    def test_identity_history_cannot_be_hidden_by_terminal_status(self):
        jobs=Jobs(self.root/"jobs.sqlite3",max_active=1)
        with jobs.connection() as db:
            db.execute("INSERT INTO job_tombstones VALUES (?,?,?,?)",("1"*32,"gway-001","a"*64,"succeeded"))
        self.assertFalse(jobs.identity_history_empty())
        with self.assertRaisesRegex(RuntimeError,"retained receipts"):
            jobs.freeze_empty_identity(self.token)
        with jobs.connection() as db:
            self.assertIsNone(db.execute("SELECT token FROM job_admission_gate").fetchone())

    def test_interrupted_second_identity_freeze_keeps_journal_and_first_gate(self):
        jobs=Jobs(self.root/"jobs.sqlite3",max_active=1)
        tx=identity.Transition(self.root)
        tx.expected_uid=os.geteuid()
        def call(user,op,token):
            if op=="inspect":
                return
            if user=="target":
                raise RuntimeError("synthetic lost acknowledgement")
            jobs.freeze_empty_identity(token)
        tx.call=call
        with patch.object(identity,"selected_user",return_value="previous"),patch.object(identity,"validated_account"),patch("gway_remote.node_exec_identity.validated_account"):
            with self.assertRaisesRegex(RuntimeError,"lost acknowledgement"):
                tx.begin("target")
            journal=tx.read()
            self.assertEqual(journal["phase"],"pending")
            self.assertTrue(jobs.identity_transition_status(journal["token"])["empty_identity_ledger"])
            with self.assertRaisesRegex(RuntimeError,"explicit operator review"):
                tx.begin("target")
            other=self.root/"target"
            other.mkdir(mode=0o700)
            target=Jobs(other/"jobs.sqlite3",max_active=1)
            def recovered(user,op,token):
                ledger=jobs if user=="previous" else target
                if op=="freeze":
                    ledger.freeze_empty_identity(token)
                elif op=="status":
                    self.assertTrue(ledger.identity_transition_status(token)["empty_identity_ledger"])
                elif op=="units":
                    self.assertEqual(user,"previous")
                else:
                    self.fail(op)
            tx.call=recovered
            with self.assertRaisesRegex(RuntimeError,"ownership mismatch"):
                tx.resume("b"*32)
            tx.resume(journal["token"])
            self.assertTrue(target.identity_transition_status(journal["token"])["empty_identity_ledger"])



class TypedDeploymentFreezeTest(unittest.TestCase):
    def test_typed_reservation_and_dispatch_fenced_without_rewriting_receipts(self):
        import sqlite3
        from datetime import datetime, timedelta, timezone
        from gway_remote.watchtower_exec_transport import RequestLedger
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o700)
            ledger = RequestLedger(root/"requests.sqlite3")
            def reserve(rid):
                return ledger.reserve_deployment(request_id=rid, node="gway-001",
                    application="agentops", revision="a"*40, principal="fixture",
                    host_key_sha256="b"*64,
                    expires_at=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat())
            rid, other, token = "c"*32, "d"*32, "e"*32
            before = reserve(rid)
            self.assertTrue(ledger.freeze_for_legacy_transition(token, profile_aware=True)["profile_rollback_ready"])
            with self.assertRaises(sqlite3.IntegrityError):
                reserve(other)
            with self.assertRaises(sqlite3.IntegrityError):
                ledger.claim_dispatch(rid)
            self.assertEqual(ledger.get(rid), before)
            self.assertEqual(reserve(rid), before)
            ledger.thaw_admission(token, profile_aware=True)
            self.assertEqual(ledger.get(rid), before)
            self.assertTrue(ledger.claim_dispatch(rid))

if __name__=="__main__":
    unittest.main()
