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
from gway_remote.node_exec_contract import EXPERIMENTAL_RUNTIME_PROFILES


class NegotiatedProfiles981(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.jobs = w.Jobs(self.path / "jobs.sqlite3", max_active=3)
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
        stack.enter_context(patch.object(w,"configured_max_active",return_value=3))
        stack.enter_context(patch.object(protocol,"require_account"))
        stack.enter_context(patch.object(policy,"allowed_profiles",side_effect=lambda n:self.gateway_policy))
        original = self.jobs.submit
        stack.enter_context(patch.object(self.jobs,"submit",side_effect=lambda *a,**kw:original(*a,**kw,execute=self.launch)))

    def invoke(self,payload):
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

    def test_bilateral_negotiation_and_async_receipt_binding(self):
        key="1"*32
        result=self.start(key,"extended")
        self.assertEqual(result["status"],"dispatched")
        self.assertEqual(result["runtime_seconds"],900)
        self.assertEqual([x["operation"] for x in self.calls],["runtime_profiles","submit_profile"])
        self.assertEqual(self.ledger.profile_binding(key),{"profile":"extended","seconds":900})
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
        self.mode=None
        self.assertEqual(auth.result(principal=self.principal,request_id=key)["status"],"succeeded")
        self.assertEqual(ledger.get(key)["state"],"succeeded")

    def test_atomic_capacity_and_legacy_sql_fences(self):
        self.start("6"*32,"extended")
        self.start("7"*32,"standard")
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

    def test_extended_limit_with_spare_capacity_and_single_slot(self):
        self.start("a"*32,"extended")
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            self.jobs.submit(self.node.node,"true",request_id="b"*32,
                             experimental_profile="extended")
        single=w.Jobs(self.path/"single.sqlite3",max_active=1)
        with self.assertRaisesRegex(RuntimeError,"capacity"):
            single.submit(self.node.node,"true",experimental_profile="standard",execute=Mock())



if __name__=="__main__":
    unittest.main()
