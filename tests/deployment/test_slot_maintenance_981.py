"""Exercise both installer maintenance routes without touching host state.

Systemd lifecycle and account authority are fixtures; filesystem and SQLite
gates, package archives, adoption and exchanges are real.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gway_remote.node_exec_worker import Jobs
from gway_remote.watchtower_exec_transport import RequestLedger

SCRIPTS=Path(__file__).resolve().parents[2]/"scripts"
sys.path.insert(0,str(SCRIPTS))
try:
    spec=importlib.util.spec_from_file_location("slot_coordinator",SCRIPTS/"slot-maintenance.py")
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
finally:
    sys.path.remove(str(SCRIPTS))


class MaintenanceIntegration981(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.source=self.root/"source"
        self.source.mkdir()
        self.pkg=self.source/"gway_remote"
        self.pkg.mkdir()
        for name in ("__init__","__main__","node_exec_worker","mcp_http",
                     "mcp_bearer_gateway","mcp_link_http","periodic_execution_health",
                     "agentops_coordination","agentops_status_channel"):
            (self.pkg/(name+".py")).write_text("value=1\n")
        (self.pkg/"node_exec_update_gate.py").write_text(
            "GATE_CAPABILITY_VERSION=2\nGATE_RUNTIME_BUDGETS=(60,300,900)\n")
        (self.pkg/"watchtower_exec_update_gate.py").write_text(
            "def transition_all(): pass\n")
        units=self.source/"deploy/mcp-bearer"
        units.mkdir(parents=True)
        (units/"test.service").write_text("[Service]\n")
        subprocess.run(["git","init","-q",str(self.source)],check=True)
        self.first=self.commit("1")
        self.install_root=self.root/"installed"
        self.install_root.mkdir()
        self.token="a"*32
        self.state=self.root/"state"
        self.state.mkdir(mode=0o700)
        self.jobs=Jobs(self.state/"jobs.sqlite3",max_active=1)
        self.gateway=RequestLedger(self.state/"requests.sqlite3")
        for name,value in (("require_quiescence",True),("require_independent",None),
                           ("snapshot",{"inventory":{},"states":{}}),
                           ("stop_consumers",True),("restore_consumers",None)):
            p=patch.object(m.maintenance,name,return_value=value)
            self.addCleanup(p.stop)
            p.start()

    def commit(self,value):
        (self.pkg/"__main__.py").write_text("value="+value+"\n")
        subprocess.run(["git","-C",str(self.source),"add","."],check=True)
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
            "user.email=test@example.invalid","commit","-qm",value],check=True)
        return subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()

    def coordinator(self,kind):
        c=m.Coordinator(self.install_root,kind,self.source)
        c.user=lambda:"synthetic"
        def run_as(user,code,*args):
            if len(args)==1:
                return str(self.install_root/"current/gway_remote/node_exec_worker.py")
            _,op,token=args
            if kind=="node":
                if op=="freeze":
                    self.jobs.freeze_admission(token)
                if op=="thaw":
                    self.jobs.thaw_admission(token)
                with self.jobs.connection() as db:
                    owner=db.execute("SELECT token FROM job_admission_gate").fetchone()
                    if owner and owner["token"]!=token:
                        raise RuntimeError("wrong owner")
                return json.dumps({"frozen":owner is not None,"ready":True})
            if op=="freeze":
                report=self.gateway.freeze_for_legacy_transition(token)
            elif op=="status":
                report=self.gateway.transition_status(token)
            elif op=="owner":
                report=self.gateway.transition_owner_status(token)
            else:
                self.gateway.thaw_admission(token)
                report={"thawed":True}
            return json.dumps({**report,"auxiliary":[]})
        c.run_as=run_as
        return c

    def test_node_adoption_update_and_recovery_after_physical_commit(self):
        old=m.node.install(self.source,self.install_root,expected_uid=os.geteuid())
        historical=self.install_root/".package-releases"/old["sha256"]/"gway_remote"
        original=m.s._tree(historical)
        second=self.commit("2")
        c=self.coordinator("node")
        c.begin(second,self.token,self.first)
        self.assertEqual(os.readlink(self.install_root/"gway_remote"),"current/gway_remote")
        self.assertEqual(m.s.inspect(self.install_root/"current")["revision"],self.first)
        c.select(self.token)
        c.verify(self.token)
        # Crash after the slot journal has been removed but before the
        # outer journal records physical completion.
        original_write=c.write
        def lost(r):
            if r["phase"]=="physical-complete":
                raise OSError("lost completion acknowledgement")
            original_write(r)
        with patch.object(c,"write",side_effect=lost):
            with self.assertRaisesRegex(OSError,"lost completion"):
                c.finish(self.token)
        self.assertFalse((self.install_root/m.s.JOURNAL).exists())
        self.assertTrue(self.jobs.identity_transition_status(self.token)["empty_identity_ledger"])
        c=self.coordinator("node")
        c.finish(self.token)
        self.assertFalse(c.path.exists())
        self.assertEqual(m.s._tree(historical),original)
        self.assertEqual(m.s.inspect(self.install_root/"current")["revision"],second)
        self.assertEqual(m.s.inspect(self.install_root/"previous")["revision"],self.first)
        self.assertFalse((self.install_root/m.CONTROL).exists())

    def test_watchtower_adoption_lost_exchange_ack_preserves_legacy_history(self):
        old=m.watch.stage(self.source,self.first,self.install_root)
        original=m.s._tree(old)
        second=self.commit("2")
        c=self.coordinator("watchtower")
        with patch.object(m.watch,"snapshot_units",return_value={"synthetic":"unit"}):
            real=m.s.exchange
            def lost(a,b):
                real(a,b)
                raise OSError("lost adoption acknowledgement")
            with patch.object(m.s,"exchange",side_effect=lost):
                with self.assertRaisesRegex(OSError,"lost adoption"):
                    c.begin(second,self.token,None)
            self.assertTrue((self.install_root/m.adoption.JOURNAL).exists())
            self.assertTrue(self.gateway.transition_owner_status(self.token)["frozen"])
            c=self.coordinator("watchtower")
            c.resume(self.token)
            self.assertFalse((self.install_root/"current").is_symlink())
            c.select(self.token)
            c.select(self.token,restore=True)
            # Full Watchtower verification requires two real services and
            # loopback health; fixture certifies only selected static bytes.
            r=c.owned(self.token)
            r["phase"]="verified"
            c.write(r)
            with patch.object(c,"verify_runtime",return_value=None):
                c.finish(self.token)
        self.assertEqual(m.s._tree(old),original)
        self.assertEqual(m.s.inspect(self.install_root/"current")["revision"],self.first)
        self.assertFalse(self.gateway.transition_owner_status(self.token)["frozen"])
        self.assertFalse((self.install_root/m.s.STAGING).exists())

    def test_quiescence_refusal_keeps_legacy_layout_untouched(self):
        old=m.node.install(self.source,self.install_root,expected_uid=os.geteuid())
        second=self.commit("2")
        c=self.coordinator("node")
        with patch.object(m.maintenance,"require_independent",side_effect=RuntimeError("consumer active")):
            with self.assertRaisesRegex(RuntimeError,"consumer active"):
                c.begin(second,self.token,self.first)
        self.assertEqual(os.readlink(self.install_root/"gway_remote"),
                         ".package-releases/"+old["sha256"]+"/gway_remote")
        self.assertFalse(c.path.exists())

    def test_apply_restores_original_after_verification_failure(self):
        old=m.node.install(self.source,self.install_root,expected_uid=os.geteuid())
        second=self.commit("2")
        c=self.coordinator("node")
        original=c.verify
        def verify(token):
            if c.owned(token)["intent"]=="candidate":
                raise RuntimeError("synthetic failed health")
            return original(token)
        with patch.object(c,"verify",side_effect=verify):
            with self.assertRaisesRegex(RuntimeError,"original restored"):
                c.apply(self.token,second,self.first)
        self.assertEqual(m.s.inspect(self.install_root/"current")["revision"],self.first)
        self.assertFalse(c.path.exists())
        self.assertTrue((self.install_root/".package-releases"/old["sha256"]).is_dir())

    def test_apply_resumes_after_lost_outer_completion(self):
        m.node.install(self.source,self.install_root,expected_uid=os.geteuid())
        second=self.commit("2")
        c=self.coordinator("node")
        c.begin(second,self.token,self.first)
        c.select(self.token)
        c.verify(self.token)
        original=c.write
        def lost(record):
            if record["phase"]=="physical-complete":
                raise OSError("lost completion")
            original(record)
        with patch.object(c,"write",side_effect=lost):
            with self.assertRaisesRegex(OSError,"lost completion"):
                c.apply(self.token)
        c=self.coordinator("node")
        c.apply(self.token)
        self.assertEqual(m.s.inspect(self.install_root/"current")["revision"],second)
        self.assertFalse(c.path.exists())
        # Lost final ACK after the outer journal was removed: return
        # the bounded completion receipt, not a fresh freeze.
        self.assertEqual(c.apply(self.token,second),c.store.state())
        self.assertFalse(c.path.exists())

