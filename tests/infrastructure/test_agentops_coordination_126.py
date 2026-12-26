"""Native cross-node coordination: no GitHub, no HTTP, no shell authority."""
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from gway_remote import agentops_coordination as c, agentops_wire as wire
from gway_remote.node_exec_protocol import serve_one

EPOCH="a"*32
NODES=["gway-001","gway-004"]
REPO="b"*64
IDENT="c"*64
HIST="d"*64

def intent(identity=IDENT,token="e"*32,repo=REPO,state="pending"):
    return {"repo":repo,"identity":identity,"token":token,"state":state}


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"state.sqlite3"
        self.ledger=c.Ledger(self.path,epoch=EPOCH,members=NODES)
        self.ledger.initialize([HIST])

    def test_simultaneous_two_node_reservation_and_replay(self):
        gate=Barrier(2)
        def attempt(node):
            gate.wait(timeout=5)
            return self.ledger.resolve(node,intent(token=("1" if node==NODES[0] else "2")*32))
        with ThreadPoolExecutor(max_workers=2) as pool:
            rows=list(pool.map(attempt,NODES))
        self.assertEqual(sorted(row["state"] for row in rows),["replayed","reserved"])
        winner=next(i for i,r in enumerate(rows) if r["state"]=="reserved")
        loser=1-winner
        claim=rows[winner]
        self.assertEqual(self.ledger.resolve(NODES[winner],{**claim,"state":"pending"}),claim)
        different=intent("f"*64,token="3"*32)
        self.assertEqual(self.ledger.resolve(NODES[loser],different)["state"],"reserved")
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[loser],{**claim,"state":"terminal"})
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[winner],{**claim,"state":"terminal","token":"0"*32})
        self.assertEqual(self.ledger.resolve(NODES[winner],{**claim,"state":"terminal"})["state"],"released")
        self.assertEqual(self.ledger.resolve(NODES[winner],{**claim,"state":"terminal"})["state"],"released")
        self.assertEqual(self.ledger.resolve(NODES[loser],different)["state"],"reserved")
        self.assertEqual(self.ledger.resolve(NODES[winner],{**claim,"state":"pending"})["state"],"replayed")
        self.assertEqual(self.ledger.resolve(NODES[0],intent(HIST))["state"],"replayed")
        self.assertEqual(self.ledger.counts(),{"historical":1,"released":1,"reserved":1})

    def test_same_issue_concurrent_invocations_keep_distinct_receipts(self):
        first = {**intent("1"*64, "1"*32), "issue_key": "a"*64}
        duplicate = {**intent("2"*64, "2"*32), "issue_key": "a"*64}
        other = {**intent("3"*64, "3"*32), "issue_key": "b"*64}
        with sqlite3.connect(self.path) as db:
            if "issue_key" not in {row[1] for row in db.execute("PRAGMA table_info(reservations)")}:
                db.execute("ALTER TABLE reservations ADD COLUMN issue_key TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_issue_key ON reservations(repo,issue_key) WHERE state='reserved' AND issue_key IS NOT NULL")
        gate = Barrier(2)
        def attempt(pair):
            node, row = pair
            gate.wait(timeout=5)
            return self.ledger.resolve(node, row)
        with ThreadPoolExecutor(max_workers=2) as pool:
            admitted = list(pool.map(attempt, zip(NODES, [first, duplicate])))
        self.assertEqual(sorted(row["state"] for row in admitted), ["reserved", "reserved"])
        winner = next(i for i, row in enumerate(admitted) if row["state"] == "reserved")
        self.assertEqual(self.ledger.resolve(NODES[1-winner], other)["state"], "reserved")
        rival = [first, duplicate][1-winner]
        # Terminal evidence for the other issue cannot release the winning claim.
        self.assertEqual(self.ledger.resolve(NODES[1-winner], {**other, "state": "terminal"})["state"], "released")
        self.assertEqual(self.ledger.resolve(NODES[1-winner], rival)["state"], "reserved")
        claim = {**admitted[winner], "state": "terminal"}
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[winner], {**claim, "issue_key": "b"*64})
        self.assertEqual(self.ledger.resolve(NODES[winner], claim)["state"], "released")
        self.assertEqual(self.ledger.resolve(NODES[1-winner], rival)["state"], "reserved")

    def test_legacy_metadata_does_not_exclude_issues_but_external_writers_still_conflict(self):
        legacy = intent("1"*64, "1"*32)
        scoped = {**intent("2"*64, "2"*32), "issue_key": "a"*64}
        self.assertEqual(self.ledger.resolve(NODES[0], legacy)["state"], "reserved")
        self.assertEqual(self.ledger.resolve(NODES[1], scoped)["state"], "reserved")
        self.assertEqual(self.ledger.resolve(NODES[0], {**legacy, "state": "terminal"})["state"], "released")
        self.assertEqual(self.ledger.resolve(NODES[1], scoped)["state"], "reserved")
        self.assertEqual(self.ledger.resolve(NODES[0], intent("3"*64, "3"*32))["state"], "reserved")
        external = {**intent("4"*64, "4"*32), "kind": "external_repository"}
        enabled = c.Ledger(self.path, epoch=EPOCH, members=NODES, external_enabled=True)
        self.assertEqual(enabled.resolve(NODES[0], external)["state"], "busy")

    def test_legacy_repo_index_migrates_without_retiring_claims(self):
        first=self.ledger.resolve(NODES[0],intent())
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE UNIQUE INDEX active_repo ON reservations(repo) WHERE state='reserved'")
        second=intent("f"*64,token="3"*32)
        with self.assertRaises(ValueError):
            c.Ledger(self.path,epoch="9"*32,members=NODES).resolve(NODES[1],second)
        with sqlite3.connect(self.path) as db:
            self.assertIsNotNone(db.execute("SELECT name FROM sqlite_master WHERE name='active_repo'").fetchone())
        self.assertEqual(self.ledger.resolve(NODES[1],second)["state"],"reserved")
        self.assertEqual(self.ledger.resolve(NODES[0],{**first,"state":"pending"}),first)
        self.assertEqual(self.ledger.counts(),{"historical":1,"reserved":2})

    def test_missing_or_wrong_epoch_never_creates_or_resets(self):
        with self.assertRaises((OSError,ValueError)):
            c.Ledger(self.path.with_name("absent"),epoch=EPOCH,members=NODES).resolve(NODES[0],intent())
        self.assertFalse(self.path.with_name("absent").exists())
        with self.assertRaises(ValueError):
            c.Ledger(self.path,epoch="9"*32,members=NODES).resolve(NODES[0],intent())
        with self.assertRaises(FileExistsError):
            self.ledger.initialize([])

    def test_lost_ack_does_not_release_or_redispatch(self):
        first=intent()
        class Wire:
            fail=True
            def invoke(self,p):
                node=p["node"]; op=p["operation"]
                if op.endswith("snapshot"):
                    data={"node":node,"epoch":EPOCH,"intents":[first] if node==NODES[0] else []}
                else:
                    if self.fail: raise OSError("lost ack")
                    data={"node":node,"epoch":EPOCH,"applied":len(p["decisions"])}
                return {"node":node,"request_id":p["request_id"],"result":data}
        wire=Wire()
        self.assertEqual(c.tick(self.ledger,wire,canary=True)[NODES[0]]["state"],"unavailable")
        self.assertEqual(self.ledger.counts()["reserved"],1)
        wire.fail=False
        self.assertEqual(c.tick(self.ledger,wire,canary=True)[NODES[0]]["state"],"ok")
        self.assertEqual(self.ledger.counts()["reserved"],1)

    def test_node_exchange_managed_current_requires_exact_registered_revision(self):
        from types import SimpleNamespace
        home=Path(self.tmp.name)/"home"
        base=home/".local/share/gway-agent-ops"
        revision="1"*40
        old=base/"releases"/revision/"bin"
        new=base/"releases"/("2"*40)/"bin"
        for directory in (old,new):
            directory.mkdir(parents=True)
            for name in ("agent","agent-mcp"):
                exe=directory/name
                exe.write_text("#!/bin/sh\\n")
                exe.chmod(0o755)
        current=base/"current"
        current.symlink_to(old.parent,target_is_directory=True)
        req={"operation":"agentops_coordination_snapshot","node":NODES[0],
             "request_id":"e"*32,"epoch":EPOCH}
        reply={"node":NODES[0],"epoch":EPOCH,"intents":[]}
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps(reply)))
        reg=SimpleNamespace(revision=revision,executable=str(current/"bin/agent-mcp"))
        with patch.object(c.Path,"home",return_value=home), patch("gway_remote.mcp_node_providers._registration",return_value=reg):
            self.assertEqual(wire.node_exchange(NODES[0],req,registrations=[],runner=runner),reply)
            self.assertEqual(runner.call_args.args[0],[str(old/"agent"),"coordination-exchange"])
            reg.executable=str(old/"agent-mcp")
            self.assertEqual(wire.node_exchange(NODES[0],req,registrations=[],runner=runner),reply)
            reg.executable=str(current/"bin/agent-mcp")
            current.unlink()
            current.symlink_to(new.parent,target_is_directory=True)
            runner.reset_mock()
            with self.assertRaises(ValueError):
                wire.node_exchange(NODES[0],req,registrations=[],runner=runner)
            reg.executable=str(new/"agent-mcp")
            with self.assertRaises(ValueError):
                wire.node_exchange(NODES[0],req,registrations=[],runner=runner)
            runner.assert_not_called()

    def test_node_verb_not_public_and_requires_relay(self):
        req={"operation":"agentops_coordination_snapshot","node":NODES[0],
             "request_id":"e"*32,"epoch":EPOCH}
        with patch("gway_remote.node_exec_protocol.require_account"), patch("gway_remote.agentops_wire.node_exchange",return_value={"ok":True}) as call:
            with self.assertRaises(PermissionError):
                serve_one(json.dumps(req).encode(),hostname=NODES[0],trusted_relay=False)
            call.assert_not_called()
            self.assertEqual(serve_one(json.dumps(req).encode(),hostname=NODES[0],trusted_relay=True)["result"],{"ok":True})
            call.assert_called_once_with(NODES[0],req)
            with self.assertRaises(ValueError):
                serve_one(json.dumps({**req,"command":"anything"}).encode(),hostname=NODES[0],trusted_relay=True)

    def test_quota_wire_matches_supported_outcomes(self):
        self.assertEqual(wire.QUOTA_OUTCOMES, set(c.QUOTA_BACKOFF))

    def test_wire_correlation_and_bound_input(self):
        transport=Mock()
        transport.invoke.return_value={"node":NODES[1],"request_id":"0"*32,"result":{}}
        with self.assertRaises(ValueError):
            c.exchange(transport,NODES[0],EPOCH,"agentops_coordination_snapshot")
        with self.assertRaises(ValueError):
            c.exchange(transport,NODES[0],EPOCH,"agentops_coordination_apply",[{"command":"x"}])


class ExternalClaims(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"state.sqlite3"
        self.ledger=c.Ledger(self.path,epoch=EPOCH,members=NODES,external_enabled=True)
        self.ledger.initialize([])

    def test_exclusive_external_against_issues_in_both_directions(self):
        external={**intent("1"*64), "kind":"external_repository"}
        issue=intent("2"*64)
        self.assertEqual(self.ledger.resolve(NODES[0],issue)["state"],"reserved")
        self.assertEqual(self.ledger.resolve(NODES[1],external)["state"],"busy")
        self.ledger.resolve(NODES[0],{**issue,"state":"terminal"})
        self.assertEqual(self.ledger.resolve(NODES[1],external)["state"],"reserved")
        self.assertEqual(self.ledger.resolve(NODES[0],intent("3"*64))["state"],"busy")
        self.assertEqual(self.ledger.resolve(NODES[0],{**external,"identity":"4"*64})["state"],"busy")
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[0],{**external,"state":"terminal"})
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[1],{**intent("1"*64),"state":"terminal"})
        self.assertEqual(self.ledger.resolve(NODES[1],{**external,"state":"terminal"})["state"],"released")
        self.assertEqual(self.ledger.resolve(NODES[1],external)["state"],"replayed")
        self.assertEqual(self.ledger.resolve(NODES[0],intent("3"*64))["state"],"reserved")

    def test_two_external_claims_concurrent_and_lost_ack(self):
        gate=Barrier(2)
        def attempt(i):
            gate.wait(timeout=5)
            row={**intent(str(i+1)*64, token=str(i+1)*32),"kind":"external_repository"}
            return self.ledger.resolve(NODES[i],row)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(attempt,range(2)))
        self.assertEqual(sorted(r["state"] for r in results),["busy","reserved"])
        winner=next(i for i,r in enumerate(results) if r["state"]=="reserved")
        self.assertEqual(self.ledger.resolve(NODES[winner],{**results[winner],"state":"pending"}),results[winner])
        self.assertEqual(self.ledger.counts()["reserved"],1)

    def test_disabled_creation_but_existing_release_and_fence(self):
        external={**intent(),"kind":"external_repository"}
        disabled=c.Ledger(self.path,epoch=EPOCH,members=NODES)
        with self.assertRaises(ValueError):
            disabled.resolve(NODES[0],external)
        self.ledger.resolve(NODES[0],external)
        self.assertEqual(disabled.resolve(NODES[1],intent("2"*64))["state"],"busy")
        self.assertEqual(disabled.resolve(NODES[0],{**external,"state":"terminal"})["state"],"released")


class ScopedQuotaTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timedelta, timezone
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"state.sqlite3"
        self.scope={"node":NODES[0],"issue_identity":IDENT,"account_partition":"7"*64,
                    "probe_identity":"8"*64,
                    "expires_at":(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()}
        self.ledger=c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_scopes=[self.scope])
        self.ledger.initialize([])
        self.probe={**intent("8"*64,token="9"*32,repo="7"*64),"kind":"quota_probe"}

    def test_general_mode_cannot_bypass_scoped_identity_or_retry_checks(self):
        ledger=c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_enabled=True,
                        quota_scopes=[self.scope],dispatch_retired=True)
        scoped={**self.probe,"issue_identity":IDENT}
        for attempt in range(2):
            for invalid in (self.probe,{**scoped,"issue_identity":"f"*64}):
                with self.assertRaises(c.QuotaScopeDenied):
                    ledger.resolve(NODES[0],invalid)
            self.assertEqual(ledger.resolve(NODES[0],scoped)["state"],"reserved")
        self.assertEqual(ledger.resolve(NODES[0],{**self.probe,"state":"terminal",
                                                "outcome":"unknown"})["state"],"released")

    def test_older_destination_requires_live_exact_authorization(self):
        current=c.Ledger(self.path,epoch=EPOCH,members=NODES,dispatch_retired=True,
                         quota_scopes=[self.scope])
        with self.assertRaises(c.QuotaScopeDenied):
            current.resolve(NODES[0],self.probe)
        original=self.ledger.resolve(NODES[0],intent())
        with current.transaction() as db:
            before=tuple(db.execute("SELECT * FROM reservations").fetchone())
        for node,probe in [(NODES[1],self.probe),
                           (NODES[0],{**self.probe,"issue_identity":"5"*64}),
                           (NODES[0],{**self.probe,"repo":"4"*64}),
                           (NODES[0],{**self.probe,"identity":"3"*64})]:
            with self.assertRaises(c.QuotaScopeDenied):
                current.resolve(node,probe)
        self.assertEqual(current.resolve(NODES[0],self.probe)["state"],"reserved")
        with current.transaction() as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM reservations")],[before])
        current.resolve(NODES[0],{**original,"state":"terminal"})
        current.resolve(NODES[0],{**self.probe,"state":"terminal","outcome":"unknown"})
        self.assertEqual(current.resolve(NODES[0],self.probe)["state"],"replayed")

    def test_older_destination_cannot_use_released_or_foreign_evidence(self):
        original=self.ledger.resolve(NODES[1],intent())
        for phase in ("foreign","released"):
            if phase=="released":
                self.ledger.resolve(NODES[1],{**original,"state":"terminal"})
            with self.assertRaises(c.QuotaScopeDenied):
                self.ledger.resolve(NODES[0],self.probe)

    def test_exact_destination_acceptance_and_single_probe(self):
        scoped={**self.probe,"issue_identity":IDENT}
        for node,row in [(NODES[0],self.probe),(NODES[1],scoped),
                         (NODES[0],{**scoped,"repo":"6"*64}),
                         (NODES[0],{**scoped,"issue_identity":"6"*64}),
                         (NODES[0],{**scoped,"identity":"5"*64})]:
            with self.assertRaises(ValueError):
                self.ledger.resolve(node,row)
        self.assertEqual(self.ledger.resolve(NODES[0],scoped),{**self.probe,"state":"reserved"})
        self.assertEqual(self.ledger.counts(),{})
        # Existing global authority is unchanged; same account still exclusive.
        broad=c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_enabled=True)
        self.assertEqual(broad.resolve(NODES[1],{**self.probe,"identity":"5"*64})["state"],"busy")
        revoked=c.Ledger(self.path,epoch=EPOCH,members=NODES)
        self.assertEqual(revoked.resolve(NODES[0],{**self.probe,"state":"terminal","outcome":"eligible"})["state"],"released")
        self.assertEqual(self.ledger.resolve(NODES[0],self.probe)["state"],"replayed")

    def test_expired_or_revoked_scope_denied(self):
        for scopes in ([],[{**self.scope,"expires_at":"2000-01-01T00:00:00Z"}]):
            ledger=c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_scopes=scopes)
            with self.assertRaises(ValueError):
                ledger.resolve(NODES[0],{**self.probe,"issue_identity":IDENT})

    def test_clean_start_and_cut_preserve_only_account_authority(self):
        fresh=self.path.with_name("fresh.db")
        with patch.object(c,"DATABASE",fresh), patch.object(c,"load_config",return_value={
                "epoch":EPOCH,"members":NODES}), patch("sys.argv",["coordination","--initialize"]):
            self.assertEqual(c.main(),0)
            with self.assertRaises(FileExistsError):
                c.main()
        ledger=c.Ledger(fresh,epoch=EPOCH,members=NODES,external_enabled=True,quota_enabled=True)
        ledger.resolve(NODES[0],{**intent(),"kind":"external_repository"})
        ledger.resolve(NODES[1],self.probe)
        self.assertEqual(ledger.counts(),{"reserved":1})
        class Empty:
            def invoke(self,p):
                data={"node":p["node"],"epoch":EPOCH}
                if p["operation"].endswith("snapshot"):
                    data["intents"]=[]
                else:
                    data.update(applied=0,dispatch_cut=True)
                return {"node":p["node"],"request_id":p["request_id"],"result":data}
        c.tick(ledger,Empty())
        self.assertEqual(ledger.counts(),{})
        self.assertEqual(ledger.resolve(NODES[0],{**self.probe,"identity":"4"*64})["state"],"busy")

    def test_withdrawal_before_read_handles_lost_grant(self):
        scoped={**self.probe,"issue_identity":IDENT}
        self.ledger.resolve(NODES[0],scoped)
        withdraw={**self.probe,"state":"terminal","outcome":"unknown","withdraw":True}
        with self.assertRaises(ValueError):
            self.ledger.resolve(NODES[1],withdraw)
        for item in (withdraw,{**withdraw,"identity":"2"*64}):
            receipt=self.ledger.resolve(NODES[0],item)
            self.assertEqual(receipt["state"],"released")
            self.assertNotIn("withdraw",receipt)
            self.assertEqual(self.ledger.resolve(NODES[0],item),receipt)
        self.assertEqual(self.ledger.resolve(NODES[0],scoped)["state"],"replayed")

    def test_denied_pending_does_not_block_independent_ack(self):
        self.ledger.resolve(NODES[0],intent())
        other=intent("f"*64,token="1"*32)
        denied={**self.probe,"identity":"5"*64}
        applied=[]
        class Wire:
            def invoke(self,p):
                node=p["node"]
                if p["operation"].endswith("snapshot"):
                    data={"node":node,"epoch":EPOCH,"intents":[denied,other] if node==NODES[0] else []}
                else:
                    applied.extend(p["decisions"])
                    data={"node":node,"epoch":EPOCH,"applied":len(p["decisions"])}
                return {"node":node,"request_id":p["request_id"],"result":data}
        result=c.tick(self.ledger,Wire())
        self.assertEqual(result[NODES[0]]["quota_denied"],1)
        self.assertEqual(result[NODES[0]]["unsupported"],1)
        self.assertEqual(applied,[])
        self.assertEqual(self.ledger.counts(),{"reserved":1})

    def test_independent_cut_orders_and_lost_reply(self):
        old=c.Ledger(self.path,epoch=EPOCH,members=NODES,external_enabled=True)
        writer={**intent(),"kind":"external_repository"}
        old.resolve(NODES[0],writer)
        old.resolve(NODES[1],intent("f"*64,repo="1"*64))
        current=c.Ledger(self.path,epoch=EPOCH,members=NODES,dispatch_retired=True,quota_enabled=True)
        # Gateway transitions preserve account effects without waiting on a destination.
        token="a"*32
        self.assertTrue(current.transition_gate("owner",token)["ready"])
        current.transition_gate("freeze",token)
        current.transition_gate("thaw",token)
        current.resolve(NODES[1],self.probe)
        self.assertTrue(current.transition_gate("owner",token)["ready"])
        with self.assertRaises(ValueError):
            current.resolve(NODES[0],writer)

        class Mixed:
            confirmed={NODES[1]}
            pending=[{**writer,"state":"terminal"}]
            lost=False
            def invoke(self,p):
                node=p["node"]
                data={"node":node,"epoch":EPOCH}
                if p["operation"].endswith("snapshot"):
                    data["intents"]=self.pending if node==NODES[0] else []
                elif p["decisions"]:
                    self.receipt=p["decisions"]
                    self.pending=[]
                    data["applied"]=len(p["decisions"])
                else:
                    data["applied"]=0
                    if node in self.confirmed:
                        if self.lost:
                            raise OSError("lost cut reply")
                        data["dispatch_cut"]=True
                return {"node":node,"request_id":p["request_id"],"result":data}
        wire=Mixed()
        c.tick(current,wire)
        self.assertEqual(wire.receipt,[{**writer,"state":"released"}])
        self.assertEqual(current.counts(),{"released":1})
        wire.confirmed.add(NODES[0])
        wire.lost=True
        self.assertEqual(c.tick(current,wire)[NODES[0]]["state"],"unavailable")
        self.assertEqual(current.counts(),{"released":1})
        wire.lost=False
        c.tick(current,wire)
        self.assertEqual(current.counts(),{})
        self.assertTrue(current.transition_gate("owner",token)["ready"])

    def test_gateway_replacement_keeps_account_exclusion_and_token(self):
        def reopen():
            return c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_enabled=True,dispatch_retired=True)
        old=c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_enabled=True)
        old.resolve(NODES[0],self.probe)
        token="d"*32
        other={**self.probe,"identity":"6"*64,"token":"1"*32}
        self.assertTrue(reopen().transition_gate("freeze",token)["ready"])
        self.assertTrue(reopen().transition_gate("status",token)["frozen"])
        self.assertTrue(reopen().transition_gate("thaw",token)["ready"])
        self.assertEqual(reopen().resolve(NODES[1],other)["state"],"busy")
        terminal={**self.probe,"state":"terminal","outcome":"unknown","withdraw":True}
        with self.assertRaises(ValueError):
            reopen().resolve(NODES[0],{**terminal,"token":"4"*32})
        self.assertEqual(reopen().resolve(NODES[0],terminal)["state"],"released")
        self.assertEqual(reopen().resolve(NODES[1],other)["state"],"reserved")
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE quota_probes SET token='broken' WHERE state='reserved'")
        for action in ("owner","freeze"):
            with self.assertRaises(ValueError):
                reopen().transition_gate(action,token)

    def test_scope_rejects_other_node_and_duplicate_issue(self):
        for scopes in ([{**self.scope,"node":NODES[1]}],
                       [self.scope,{**self.scope,"probe_identity":"5"*64}]):
            with self.assertRaises(ValueError):
                c.Ledger(self.path,epoch=EPOCH,members=NODES,quota_scopes=scopes)
