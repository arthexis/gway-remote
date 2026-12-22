import hashlib
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
import runpy
import unittest


PROFILE = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "recovery/group-mail-replay.py"))
KEY = hashlib.sha256(b"fixture").hexdigest()


class MailRecovery(unittest.TestCase):
    def setUp(self):
        from gway_remote.mail_service import MailService

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "snapshot.db"
        MailService(str(self.path), {}, lambda *_: self.fail("unexpected send"))

    def insert(self, state, principal="fixture"):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO mail_receipt VALUES(?,?,?,?)",
                       (principal, KEY[:32], state, 1))

    def test_distinct_principals(self):
        self.insert("accepted")
        self.insert("accepted", "other")
        data = PROFILE["receipt_evidence"](self.path, reviewed_holds={})
        self.assertEqual(len(data["deliveries"]["delivered"]), 2)
        self.assertFalse(data["deliveries"]["pending"])
        self.assertNotIn(KEY[:32], str(data))

    def test_no_implicit_resubmission(self):
        for state in ("uncertain", "attempting", "unknown"):
            with self.subTest(state=state):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("DELETE FROM mail_receipt")
                self.insert(state)
                with self.assertRaises(ValueError):
                    PROFILE["receipt_evidence"](self.path, reviewed_holds={})

    def test_stale_review(self):
        with self.assertRaises(ValueError):
            PROFILE["receipt_evidence"](self.path, reviewed_holds={KEY: KEY})
