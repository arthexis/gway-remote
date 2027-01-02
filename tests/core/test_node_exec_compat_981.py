"""Opt-in cross-revision migration/rollback acceptance for #981.

GWAY981_LEGACY_CHECKOUT must point to an isolated checkout of feefa5d.
Never use the installed worker, installed database, or live units.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gway_remote import node_exec_worker as w

LEGACY = os.environ.get("GWAY981_LEGACY_CHECKOUT")
SCRIPT = """
import json,sys,types
from unittest.mock import Mock,patch
from gway_remote import node_exec_worker as w
path,key,op=sys.argv[1:]
j=w.Jobs(path,max_active=3)
with patch.object(w,'require_account'),patch.object(w,'selected_user',return_value='synthetic'),patch.object(w,'user_manager_env',return_value={}),patch.object(w,'command_environment',return_value=__import__('os').environ.copy()),patch.object(w,'Jobs',return_value=j):
    if op=='create':
        j.submit('gway-001','printf legacy',request_id=key,execute=Mock())
        w.worker(path,key)
    elif op=='reconcile':
        j.reconcile(key,execute=Mock(return_value=types.SimpleNamespace(stdout='inactive')))
    elif op=='duplicate':
        launcher=Mock()
        j.submit('gway-001','printf candidate',request_id=key,execute=launcher)
        launcher.assert_not_called()
    print(json.dumps(j.result(key)))
"""


@unittest.skipUnless(LEGACY, "explicit isolated legacy checkout required")
class CrossVersion981(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gway981-compat-")
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "jobs.sqlite3"
        self.legacy = Path(LEGACY).resolve()

    def old(self, key, op):
        env = dict(os.environ, PYTHONPATH=str(self.legacy))
        result = subprocess.run([sys.executable, "-c", SCRIPT, str(self.db), key, op],
                                cwd=self.legacy, env=env, capture_output=True, text=True,
                                check=True, timeout=8)
        return json.loads(result.stdout)

    def stage(self, jobs, key):
        with patch.object(w, "require_account"), patch.object(w, "selected_user", return_value="synthetic"), patch.object(w, "user_manager_env", return_value={}):
            jobs.submit("gway-001", "printf candidate", request_id=key, execute=Mock())
        with jobs.connection() as db:
            db.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (w.utcnow(),key))
            db.execute("INSERT INTO job_cleanup (id,cgroup,boot,namespace,outcome,exit_code,output) VALUES (?,?,?,?,?,?,?)",
                       (key,"/synthetic/"+w.unit_name(key),"boot","namespace","succeeded",0,b"candidate"))

    def test_drained_upgrade_and_rollback_preserve_receipts(self):
        old, new = "a"*32, "b"*32
        baseline = self.old(old,"create")
        self.assertEqual((baseline["status"],baseline["stdout"]),("succeeded","legacy"))
        j = w.Jobs(self.db,max_active=3)
        self.assertEqual(j.result(old),baseline)
        self.assertTrue(j.rollback_ready()["ready"])
        self.stage(j,new)
        self.assertFalse(j.rollback_ready()["ready"])
        with patch.object(w,"_cleanup_evidence",return_value=True):
            j.finalize_cleanup(new)
        expected = j.result(new)
        self.assertTrue(j.rollback_ready()["ready"])
        self.assertEqual(self.old(new,"duplicate"),expected)
        self.assertEqual(self.old(old,"read"),baseline)
        self.assertEqual(w.Jobs(self.db,max_active=3).result(new),expected)

    def test_legacy_admission_fenced_across_processes(self):
        j=w.Jobs(self.db,max_active=3)
        token="d"*32
        j.freeze_admission(token)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.old("e"*32,"create")
        self.assertIn("executor admission closed",failure.exception.stderr)
        # A fresh process and a different transaction cannot steal the freeze.
        reopened=w.Jobs(self.db,max_active=3)
        with self.assertRaisesRegex(RuntimeError,"already frozen"):
            reopened.freeze_admission("f"*32)
        with self.assertRaisesRegex(RuntimeError,"ownership mismatch"):
            reopened.thaw_admission("f"*32)
        self.assertTrue(reopened.drain_step(token)["ready"])
        reopened.thaw_admission(token)
        self.assertEqual(self.old("e"*32,"create")["stdout"],"legacy")

    def test_old_worker_cannot_claim_or_reconcile_long_reservation(self):
        j=w.Jobs(self.db,max_active=3)
        key="7"*32
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}):
            j.submit("gway-001","printf legacy",request_id=key,execute=Mock(),
                     experimental_profile="extended")
        for op in ("create","reconcile"):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                self.old(key,op)
            self.assertIn("profile-aware executor required",failure.exception.stderr)
        self.assertEqual(j.row(key)["status"],"queued")
        self.assertEqual(j.row(key)["runtime_seconds"],900)

    def test_old_gateway_cannot_dispatch_or_finalize_negotiated_reservation(self):
        from datetime import datetime, timezone, timedelta
        from gway_remote.watchtower_exec_transport import RequestLedger
        key="8"*32
        ledger=RequestLedger(self.db)
        ledger.reserve(request_id=key,node="gway-001",command="true",
                       principal="a"*24,host_key_sha256="b"*64,
                       expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
                       profile="extended")
        script = """
import sys
from gway_remote.watchtower_exec_transport import RequestLedger
ledger=RequestLedger(sys.argv[1])
key=sys.argv[2]
if sys.argv[3]=="dispatch":
    ledger.claim_dispatch(key)
else:
    ledger.record_result_state(key,"unknown")
"""
        def old(op):
            return subprocess.run([sys.executable,"-c",script,str(self.db),key,op],
                                  cwd=self.legacy,env=dict(os.environ,PYTHONPATH=str(self.legacy)),
                                  capture_output=True,text=True,timeout=8)
        rejected=old("dispatch")
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("profile-aware relay required",rejected.stderr)
        self.assertEqual(ledger.get(key)["state"],"reserved")
        self.assertTrue(ledger.claim_dispatch(key,profile="extended"))
        ledger.mark_dispatched(key,confirmed=False)
        rejected=old("terminal")
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("profile-aware receipt required",rejected.stderr)
        self.assertEqual(ledger.get(key)["state"],"uncertain")
        ledger.record_result_state(key,"succeeded",profile="extended")
        reopened=RequestLedger(self.db)
        self.assertEqual(reopened.get(key)["state"],"succeeded")
        self.assertEqual(reopened.profile_binding(key),{"profile":"extended","seconds":900})

    def test_legacy_gateway_cannot_cross_transition_fence(self):
        from datetime import datetime,timezone,timedelta
        from gway_remote.watchtower_exec_transport import RequestLedger
        ledger=RequestLedger(self.db)
        key="9"*32
        expiry=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat()
        ledger.reserve(request_id=key,node="gway-001",command="true",principal="synthetic",
                       host_key_sha256="b"*64,expires_at=expiry)
        ledger.freeze_for_legacy_transition("a"*32)
        script="""
import sys
from gway_remote.watchtower_exec_transport import RequestLedger
ledger=RequestLedger(sys.argv[1])
if sys.argv[2]=="claim":
    ledger.claim_dispatch("9"*32)
else:
    ledger.reserve(request_id="8"*32,node="gway-001",command="true",principal="synthetic",
                   host_key_sha256="b"*64,expires_at=sys.argv[3])
"""
        def old(op):
            return subprocess.run([sys.executable,"-c",script,str(self.db),op,expiry],
                cwd=self.legacy,env=dict(os.environ,PYTHONPATH=str(self.legacy)),
                capture_output=True,text=True,timeout=8)
        for op,reason in (("claim","gateway dispatch closed"),("reserve","gateway admission closed")):
            result=old(op)
            self.assertNotEqual(result.returncode,0)
            self.assertIn(reason,result.stderr)
        self.assertEqual(ledger.get(key)["state"],"reserved")
        ledger.thaw_admission("a"*32)
        self.assertEqual(old("claim").returncode,0)
        self.assertEqual(ledger.get(key)["state"],"dispatching")

    def test_undrained_rollback_is_unsafe_and_detected(self):
        key="c"*32
        j=w.Jobs(self.db,max_active=3)
        self.stage(j,key)
        self.assertFalse(j.rollback_ready()["ready"])
        # An older dispatcher attempts to overwrite a provisional receipt;
        # the durable SQL trigger refuses even though old Python is unaware.
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.old(key,"reconcile")
        self.assertIn("cleanup evidence required", failure.exception.stderr)
        self.assertEqual(j.row(key)["status"],"running")
        self.assertFalse(j.rollback_ready()["ready"])
        self.assertEqual(j.cleanup_record(key)["outcome"],"succeeded")


if __name__ == "__main__":
    unittest.main()
