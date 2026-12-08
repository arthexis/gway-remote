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

    def test_ordinary_work_preserves_periodic_exclusivity(self):
        jobs=w.Jobs(self.root/"jobs.sqlite3",max_active=3)
        node="gway-001"
        slot=p.current_slot()
        with patch.object(w,"require_account"),patch.object(w,"selected_user",return_value="synthetic"),patch.object(w,"user_manager_env",return_value={}):
            jobs.submit(node,"true",request_id="a"*32,execute=Mock())
            with self.assertRaisesRegex(RuntimeError,"executor busy"):
                jobs.submit(node,p.COMMAND,request_id=p.request_id(node,slot),periodic_slot=slot,execute=Mock())


if __name__=="__main__":
    unittest.main()
