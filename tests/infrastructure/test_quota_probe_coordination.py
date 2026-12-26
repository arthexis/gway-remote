import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from gway_remote.agentops_coordination import Ledger, tick

NODES=["gway-001","gway-004"]
EPOCH="a"*32

def intent(n,account="b"*64):
    return {"repo":account,"identity":str(n)*64,"token":str(n)*32,
            "state":"pending","kind":"quota_probe"}

class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ledger.sqlite3"
        self.ledger=Ledger(self.path,epoch=EPOCH,members=NODES,dispatch_retired=True)
        self.ledger.initialize([])

    def test_no_remote_quota_decisions_or_polling(self):
        relay=Mock()
        tick(self.ledger,relay)
        relay.invoke.assert_not_called()
        for request in (intent(1),{**intent(1),"issue_identity":"3"*64},
                        {**intent(1),"state":"terminal","outcome":"eligible"},
                        {**intent(1),"state":"terminal","outcome":"unknown","withdraw":True}):
            with self.assertRaises(ValueError):
                self.ledger.resolve(NODES[0],request)
        with self.ledger.transaction() as db:
            for table in ("quota_probes","quota_cooldowns","reservations"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
