import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from gway_remote.agentops_coordination import Ledger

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
        self.ledger=Ledger(self.path,epoch=EPOCH,members=NODES,quota_enabled=True)
        self.ledger.initialize([])
    def test_single_probe_and_cooldown(self):
        a,b=intent(1),intent(2)
        with patch("gway_remote.agentops_coordination.time.time",return_value=1000):
            self.assertEqual(self.ledger.resolve(NODES[0],a)["state"],"reserved")
            self.assertEqual(self.ledger.resolve(NODES[1],b)["state"],"busy")
            terminal={**a,"state":"terminal","outcome":"denied"}
            with self.assertRaises(ValueError):
                self.ledger.resolve(NODES[1],terminal)
            self.assertEqual(self.ledger.resolve(NODES[0],terminal)["state"],"released")
        with patch("gway_remote.agentops_coordination.time.time",return_value=1299):
            self.assertEqual(self.ledger.resolve(NODES[1],b)["state"],"busy")
            self.ledger.resolve(NODES[0],terminal)
        with patch("gway_remote.agentops_coordination.time.time",return_value=1300):
            self.assertEqual(self.ledger.resolve(NODES[1],b)["state"],"reserved")
            self.assertEqual(self.ledger.resolve(NODES[0],a)["state"],"replayed")
    def test_concurrency_distinct_accounts_and_disconnect(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            states=list(pool.map(lambda i:self.ledger.resolve(NODES[i],intent(i+1))["state"],range(2)))
        self.assertEqual(sorted(states),["busy","reserved"])
        with patch("gway_remote.agentops_coordination.time.time",return_value=10**12):
            self.assertEqual(self.ledger.resolve(NODES[states.index("busy")],intent(states.index("busy")+1))["state"],"busy")
        self.assertEqual(self.ledger.resolve(NODES[0],intent(3,"c"*64))["state"],"reserved")
        issue={k:v for k,v in intent(4).items() if k!="kind"}
        self.assertEqual(self.ledger.resolve(NODES[0],issue)["state"],"reserved")
    def test_disabled_and_exact_outcome(self):
        a=intent(1)
        other=Ledger(self.path,epoch=EPOCH,members=NODES)
        with self.assertRaises(ValueError):
            other.resolve(NODES[0],a)
        self.ledger.resolve(NODES[0],a)
        t={**a,"state":"terminal","outcome":"unknown"}
        self.assertEqual(other.resolve(NODES[0],t)["state"],"released")
        with self.assertRaises(ValueError):
            other.resolve(NODES[0],{**t,"outcome":"eligible"})
