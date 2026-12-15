"""Schema and periodic-health regression tests; no installed state."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from gway_remote import node_exec_worker as w
from gway_remote import periodic_health_contract as p
from gway_remote.watchtower_exec_transport import RequestLedger


class SchemaAndFairness981(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)

    def test_schema_cookie_revalidates_after_ddl_and_reopens(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=3)
        with patch.object(w,"_migrate_schema",wraps=w._migrate_schema) as migrate:
            with jobs.connection() as db:
                pass
            with jobs.connection() as db:
                pass
            with w.Jobs(jobs.path,max_active=3).connection() as db:
                db.execute("DROP TRIGGER job_admission_closed")
            self.assertEqual(migrate.call_count,1)
            with jobs.connection() as db:
                self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='job_admission_closed'").fetchone())
            self.assertEqual(migrate.call_count,2)
        jobs.freeze_admission("a"*32)
        with jobs.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"admission closed"):
                db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES ('x','gway-001','true','queued','now')")

    def test_concurrent_first_open_and_gateway_schema(self):
        ledger=RequestLedger(self.root/"gateway.sqlite3")
        def connect(i):
            with ledger.connection() as db:
                return db.execute("SELECT count(*) FROM request_runtime_profile").fetchone()[0]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(connect,range(12))),[0]*12)
        with ledger.connection() as db:
            db.execute("DROP TRIGGER request_runtime_dispatch_guard")
        with ledger.connection() as db:
            self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='request_runtime_dispatch_guard'").fetchone())

    def test_periodic_probe_can_use_reserved_slot_with_long_jobs(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=3)
        node="gway-001"
        slot=p.current_slot()
        probe=p.request_id(node,slot)
        launch=Mock()
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}):
            jobs.submit(node,"true",request_id="a"*32,experimental_profile="extended",execute=launch)
            jobs.submit(node,"true",request_id="b"*32,experimental_profile="standard",execute=launch)
            jobs.submit(node,p.COMMAND,request_id=probe,periodic_slot=slot,execute=launch)
            self.assertEqual(jobs.row(probe)["runtime_seconds"],None)
            self.assertIn("--property=RuntimeMaxSec=70",launch.call_args.args[0])
            jobs.submit(node,p.COMMAND,request_id=probe,periodic_slot=slot,execute=launch)
            self.assertEqual(launch.call_count,3)
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                jobs.submit(node,"true",request_id="c"*32,execute=launch)
        self.assertEqual(jobs.rollback_ready()["active"],3)

    def test_managed_probe_uses_spare_capacity_with_ordinary_work(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=3)
        node="gway-001"
        slot=p.current_slot()
        launch=Mock()
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}):
            jobs.submit(node,"true",request_id="a"*32,execute=launch)
            jobs.submit(node,p.COMMAND,request_id=p.request_id(node,slot),periodic_slot=slot,execute=launch)
            self.assertEqual(launch.call_count,2)
            self.assertEqual(jobs.rollback_ready()["active"],2)

    def test_busy_probe_reserves_next_tick_without_replay_or_preemption(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=3)
        node="gway-001"
        slot=123456
        now=[slot*p.INTERVAL+10]
        launch=Mock()
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}),patch.object(p.time,"time",side_effect=lambda:now[0]):
            keys=[x*32 for x in "abc"]
            for key in keys:
                jobs.submit(node,"true",request_id=key,execute=launch)
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                jobs.submit(node,p.COMMAND,request_id=p.request_id(node,slot),periodic_slot=slot,execute=launch)
            self.assertEqual(launch.call_count,3)
            reopened=w.Jobs(jobs.path,max_active=3)
            with reopened.connection() as db:
                self.assertEqual(db.execute("SELECT slot FROM periodic_health_priority").fetchone()[0],slot+1)
                self.assertEqual(db.execute("SELECT count(*) FROM periodic_health_jobs").fetchone()[0],0)
                db.execute("UPDATE jobs SET status='succeeded' WHERE id=?",(keys[0],))
            now[0]=(slot+1)*p.INTERVAL-94
            from gway_remote.mcp_health_probe_contract import nonce_command
            probe_id = "e"*32
            with self.assertRaises(w.ExecutorBusy):
                reopened.submit(node, nonce_command(probe_id), request_id=probe_id,
                                health_probe=True, execute=launch)
            with reopened.connection() as db:
                self.assertFalse(db.execute("SELECT 1 FROM health_probe_jobs WHERE id=?", (probe_id,)).fetchone())
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                reopened.submit(node,"true",request_id="d"*32,execute=launch)
            self.assertEqual(reopened.rollback_ready()["active"],2)
            now[0]=(slot+1)*p.INTERVAL+3
            rid=p.request_id(node,slot+1)
            reopened.submit(node,p.COMMAND,request_id=rid,periodic_slot=slot+1,execute=launch)
            self.assertEqual(launch.call_count,4)
            self.assertEqual(reopened.rollback_ready()["active"],3)
            with reopened.connection() as db:
                db.execute("UPDATE jobs SET status='succeeded' WHERE id=?",(rid,))
            reopened.submit(node,"true",request_id="d"*32,execute=launch)
            self.assertEqual(launch.call_count,5)

    def test_priority_window_is_bounded_and_abb_unchanged(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=1)
        node="gway-001"
        slot=123456
        now=[slot*p.INTERVAL]
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}),patch.object(p.time,"time",side_effect=lambda:now[0]):
            jobs.submit(node,"true",request_id="a"*32,execute=Mock())
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                jobs.submit(node,p.COMMAND,request_id=p.request_id(node,slot),periodic_slot=slot,execute=Mock())
            with jobs.connection() as db:
                db.execute("UPDATE jobs SET status='succeeded'")
            now[0]=(slot+1)*p.INTERVAL-95
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                jobs.submit(node,"true",request_id="b"*32,execute=Mock())
            now[0]=(slot+1)*p.INTERVAL+60
            jobs.submit(node,"true",request_id="b"*32,execute=Mock())
        abb=w.Jobs(self.root/"abb.sqlite3",max_active=3)
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}):
            abb.submit("ocpp-abb-1","true",request_id="c"*32,execute=Mock())
            slot=p.current_slot()
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                abb.submit("ocpp-abb-1",p.COMMAND,request_id=p.request_id("ocpp-abb-1",slot),periodic_slot=slot,execute=Mock())


@unittest.skipUnless(__import__("os").environ.get("GWAY981_REAL_CGROUP")=="1",
                     "explicit authorized real transient unit fixture required")
class RealPeriodicPriority981(unittest.TestCase):
    def test_real_saturation_and_next_tick_priority(self):
        import os
        import socket
        import subprocess
        import time
        import uuid
        node=socket.gethostname()
        if node!="gway-001":
            self.skipTest("authorized gway-001 canary fixture only")
        root=Path(w.__file__).resolve().parent.parent
        env=w.user_manager_env()
        with tempfile.TemporaryDirectory(prefix="gway981-priority-") as d:
            jobs=w.Jobs(Path(d)/"jobs.sqlite3",max_active=1)
            slot=p.current_slot()
            now=[slot*p.INTERVAL+10]
            processes={}
            def launch(argv,**kwargs):
                # All real jobs are short, foreground-supervised fixtures.
                args=["--setenv=PYTHONPATH="+str(root) if x.startswith("--setenv=PYTHONPATH=")
                      else "--working-directory="+d if x.startswith("--working-directory=")
                      else "--property=RuntimeMaxSec=8s" if x.startswith("--property=RuntimeMaxSec=")
                      else x for x in argv]
                args[1:1]=["--wait","--quiet"]
                unit=next(x.split("=",1)[1] for x in args if x.startswith("--unit="))
                processes[unit]=subprocess.Popen(args,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            def await_status(key,states,seconds=6):
                deadline=time.monotonic()+seconds
                while time.monotonic()<deadline:
                    result=jobs.result(key)
                    if result["status"] in states:
                        return result
                    time.sleep(.03)
                self.fail("fixture status deadline expired")
            ordinary=uuid.uuid4().hex
            later=uuid.uuid4().hex
            try:
                # Only the timer wall clock is virtual; unit lifetimes and
                # worker monotonic deadlines remain real and bounded.
                with patch.object(p.time,"time",side_effect=lambda:now[0]):
                    jobs.submit(node,"sleep 1.5; printf synthetic",request_id=ordinary,execute=launch)
                    self.assertEqual(await_status(ordinary,{"running"})["status"],"running")
                    with self.assertRaisesRegex(RuntimeError,"executor busy"):
                        jobs.submit(node,p.COMMAND,request_id=p.request_id(node,slot),
                                    periodic_slot=slot,execute=launch)
                    self.assertEqual(len(processes),1)
                    original=await_status(ordinary,{"succeeded"})
                    self.assertEqual(original["stdout"],"synthetic")
                    now[0]=(slot+1)*p.INTERVAL-94
                    with self.assertRaisesRegex(RuntimeError,"executor busy"):
                        jobs.submit(node,"true",request_id=later,execute=launch)
                    self.assertEqual(len(processes),1)
                    now[0]=(slot+1)*p.INTERVAL+2
                    rid=p.request_id(node,slot+1)
                    jobs.submit(node,p.COMMAND,request_id=rid,periodic_slot=slot+1,execute=launch)
                    jobs.submit(node,p.COMMAND,request_id=rid,periodic_slot=slot+1,execute=launch)
                    self.assertEqual(len(processes),2)
                    self.assertEqual(await_status(rid,{"succeeded"})["status"],"succeeded")
                    self.assertEqual(jobs.periodic_result(node,rid)["status"],"succeeded")
                    jobs.submit(node,"printf resumed",request_id=later,execute=launch)
                    self.assertEqual(await_status(later,{"succeeded"})["stdout"],"resumed")
                    self.assertEqual(jobs.result(ordinary),original)
                    self.assertTrue(jobs.rollback_ready()["ready"])
                self.assertTrue(all(proc.wait(timeout=3)==0 for proc in processes.values()))
            finally:
                for unit,proc in processes.items():
                    subprocess.run(["systemctl","--user","stop",unit],env=env,capture_output=True,timeout=3)
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)



if __name__=="__main__":
    unittest.main()
