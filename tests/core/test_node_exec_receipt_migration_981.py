"""Isolated receipt migration: never change an identity or a live ledger."""
from pathlib import Path
import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch
import sqlite3

from gway_remote import node_exec_receipt_migration as m
from gway_remote import node_exec_worker as w
from gway_remote import periodic_health_contract as p


class ReceiptMigration981(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.source=w.Jobs(self.root/"source.sqlite3",max_active=3)
        self.target=self.root/"new.sqlite3"
        self.token="a"*32
        self.node="gway-001"
        self.key="1"*32
        self.tomb="2"*32
        slot=p.current_slot()
        self.probe=p.request_id(self.node,slot)
        with self.source.connection() as db:
            for key,command,output in ((self.key,"true",b"\x00\xff"),(self.probe,p.COMMAND,b"gway-001\n")):
                db.execute("INSERT INTO jobs(id,node,command,status,created_at,finished_at,exit_code,output) VALUES (?,?,?,?,?,?,?,?)",
                    (key,self.node,command,"succeeded",w.utcnow(),w.utcnow(),0,output))
            db.execute("INSERT INTO job_tombstones VALUES (?,?,?,?)",
                       (self.tomb,self.node,hashlib.sha256(b"true").hexdigest(),"succeeded"))
            db.execute("INSERT INTO job_runtime_profile(id,seconds,memory_max_bytes) VALUES (?,?,?)",(self.key,900,2**30))
            db.execute("INSERT INTO job_runtime_profile(id,seconds) VALUES (?,?)",(self.tomb,300))
            db.execute("INSERT INTO periodic_health_jobs VALUES (?,?)",(self.probe,slot))
            db.execute("INSERT INTO periodic_health_clock VALUES (1,?)",(slot,))
            db.execute("INSERT INTO periodic_health_priority VALUES (1,?)",(slot+1,))
        self.source.freeze_admission(self.token)

    def test_snapshot_and_publish_preserve_bytes_ids_and_fence(self):
        rows,digest=m.snapshot(self.source.path,self.token,self.node)
        self.assertEqual(m.publish_new(rows,digest,self.token,self.node,self.target),"published")
        self.assertEqual(m.snapshot(self.target,self.token,self.node),(rows,digest))
        self.assertEqual(m.publish_new(rows,digest,self.token,self.node,self.target),"recovered")
        self.assertEqual(m.snapshot(self.source.path,self.token,self.node),(rows,digest))
        target=w.Jobs(self.target,max_active=3)
        self.assertEqual(target.runtime_profile_binding(self.key),900)
        self.assertEqual(target.runtime_profile_binding(self.tomb),300)
        self.assertEqual(target.runtime_memory_binding(self.key),2**30)
        self.assertEqual(target.runtime_memory_binding(self.tomb),128*2**20)
        self.assertEqual(target.result(self.key),self.source.result(self.key))
        with target.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"admission closed"):
                db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES ('x','gway-001','true','queued','now')")

    def test_refuse_changed_snapshot_or_wrong_token_or_active_source(self):
        rows,digest=m.snapshot(self.source.path,self.token,self.node)
        with self.assertRaises(PermissionError):
            m.snapshot(self.source.path,"b"*32,self.node)
        with self.assertRaisesRegex(ValueError,"digest mismatch"):
            m.publish_new(rows,"0"*64,self.token,self.node,self.target)
        self.assertFalse(self.target.exists())
        with self.source.connection() as db:
            db.execute("UPDATE job_runtime_profile SET transition_allowed=1 WHERE id=?",(self.key,))
        with self.assertRaisesRegex(ValueError,"invalid profile"):
            m.snapshot(self.source.path,self.token,self.node)

    def test_interrupted_publication_recovers_only_exact_fenced_destination(self):
        rows,digest=m.snapshot(self.source.path,self.token,self.node)
        original=os.fsync
        def fail_directory(fd):
            import stat
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("synthetic directory sync failure")
            return original(fd)
        with patch.object(m.os,"fsync",side_effect=fail_directory):
            with self.assertRaisesRegex(OSError,"directory sync"):
                m.publish_new(rows,digest,self.token,self.node,self.target)
        self.assertTrue(self.target.exists())
        self.assertEqual(m.publish_new(rows,digest,self.token,self.node,self.target),"recovered")
        with w.Jobs(self.target,max_active=3).connection() as db:
            db.execute("UPDATE jobs SET output=? WHERE id=?",(b"conflict",self.key))
        with self.assertRaisesRegex(ValueError,"destination conflict"):
            m.publish_new(rows,digest,self.token,self.node,self.target)

    def test_pending_cleanup_and_unknown_columns_fail_closed(self):
        with self.source.connection() as db:
            db.execute("INSERT INTO job_cleanup(id,cgroup,boot,namespace) VALUES (?,?,?,?)",
                       (self.key,"/synthetic","boot","namespace"))
        with self.assertRaisesRegex(ValueError,"pending cleanup"):
            m.snapshot(self.source.path,self.token,self.node)
        with self.source.connection() as db:
            db.execute("DELETE FROM job_cleanup")
            db.execute("ALTER TABLE jobs ADD COLUMN unexpected TEXT")
        with self.assertRaisesRegex(ValueError,"unknown history columns"):
            m.snapshot(self.source.path,self.token,self.node)
