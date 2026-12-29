import os
import json
from pathlib import Path
import tempfile
import time
import unittest
from gway_remote import fault_retention as f

BOOT="a"*32
NOW = 1800000000

def rec(text, cursor="1", priority=6, boot=BOOT, epoch=NOW, **fields):
    return {"MESSAGE":text,"__CURSOR":cursor,"_BOOT_ID":boot,
            "__REALTIME_TIMESTAMP":str(epoch*1000000),"PRIORITY":str(priority), **fields}

class FaultTests(unittest.TestCase):
    def test_routine_and_hardware_and_priority(self):
        for message in ("Started session", "Accepted publickey", "Heartbeat OK", "Node contact restored"):
            self.assertEqual(f.classify(rec(message)),[])
        self.assertEqual(f.classify(rec("USB device descriptor error -71",_TRANSPORT="kernel"))[0].kind,"hardware")
        self.assertEqual(f.classify(rec("mmc0 timeout waiting for hardware interrupt",_TRANSPORT="kernel"))[0].kind,"hardware")
        self.assertEqual(f.classify(rec("real application error",priority=3))[0].kind,"error")
        self.assertEqual(f.classify(rec("usb new high-speed device",_TRANSPORT="kernel")),[])
        self.assertEqual(f.classify(rec("USB error",_TRANSPORT="stdout")),[])
    def test_monitor(self):
        import json
        fields={"_SYSTEMD_USER_UNIT":f.MONITOR}
        normal={"storage_io":{"peaks":{"write_mean_us":{"value":2000,"epoch":NOW}}}}
        self.assertEqual(f.classify(rec(json.dumps(normal),**fields)),[])
        abnormal={"storage_io":{"peaks":{"write_mean_us":{"value":10580000,"epoch":NOW}}}}
        first=f.classify(rec(json.dumps(abnormal),**fields))
        second=f.classify(rec(json.dumps(abnormal),cursor="2",epoch=NOW+60,**fields))
        self.assertEqual(first,second)
        self.assertEqual(first[0].kind,"storage:write_mean_us")
        self.assertEqual(f.classify(rec(json.dumps({"watchdog_s":6}),**fields))[0].kind,"power-monitor")
        self.assertEqual(f.classify(rec(json.dumps({"watchdog_s":12,"flags":0x10000}),**fields)),[])
        self.assertEqual(f.classify(rec(json.dumps(abnormal),_SYSTEMD_UNIT="unrelated.service")),[])
    def test_fault_only_monitor_contract(self):
        import json
        user = rec(json.dumps({"monitor_fault":{"write_mean_us":10580000}}),
                   _SYSTEMD_USER_UNIT=f.MONITOR)
        root = rec(json.dumps({"storage_observer_fault":{"write_mean_us":10580000},
                                "services":[["systemd-journald.service",1000]]}),
                   _SYSTEMD_UNIT=f.SYSTEM_OBSERVER)
        self.assertEqual(f.classify(user)[0].kind,"power-monitor")
        self.assertEqual(f.classify(root)[0].kind,"storage-observer")
        self.assertEqual(f.classify(rec(user["MESSAGE"],_SYSTEMD_USER_UNIT="other.service")),[])
        self.assertEqual(f.classify(rec(root["MESSAGE"],_SYSTEMD_UNIT="other.service")),[])
        self.assertEqual(f.classify(rec(json.dumps({"monitor_fault":{}}),_SYSTEMD_USER_UNIT=f.MONITOR)),[])
    def test_store_reopen_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"faults.sqlite3"
            one=f.classify(rec("error",priority=3))[0]
            two=f.classify(rec("error",priority=3,boot="b"*32))[0]
            s=f.Store(p)
            s.write([one,two,one],now=NOW)
            s.close()
            st=p.stat().st_mtime_ns
            s=f.Store(p)
            s.write([two,one],now=NOW)
            self.assertEqual(s.db.execute("SELECT count(*) FROM faults").fetchone()[0],2)
            self.assertEqual(p.stat().st_mtime_ns,st)
            s.write(now=NOW+91*86400)
            self.assertEqual(s.db.execute("SELECT count(*) FROM faults").fetchone()[0],0)
            self.assertEqual(s.db.execute("PRAGMA quick_check").fetchone()[0],"ok")
            s.close()
    def test_cap_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=f.Store(Path(tmp)/"faults.sqlite3",limit=2)
            faults=[f.classify(rec("fault",priority=3,cursor=str(i),epoch=NOW+i))[0] for i in range(4)]
            s.write(faults,now=NOW+4)
            self.assertEqual(s.db.execute("SELECT count(*) FROM faults").fetchone()[0],2)
            self.assertEqual(s.db.execute("SELECT dropped FROM capacity").fetchone()[0],2)
            s.write(faults,now=NOW+4)
            self.assertEqual(s.db.execute("SELECT count(*) FROM faults").fetchone()[0],2)
            self.assertEqual(s.db.execute("SELECT dropped FROM capacity").fetchone()[0],2)
            s.close()
    def test_invalid_and_bounded(self):
        self.assertEqual(f.classify(rec("error",priority=3,boot="")),[])
        self.assertEqual(f.classify({"MESSAGE":[]}),[])
        v=f.classify(rec("é"*2000,priority=3))[0]
        self.assertLessEqual(len(v.detail.encode()),f.MAX_MESSAGE_BYTES)

    def test_volatile_fault_summary_only_counts_recent_accepted_faults(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            store = f.Store(directory / "faults.sqlite3")
            try:
                store.write([f.Fault("old", (NOW-901)*1000000, BOOT, "private", "hardware", "secret"),
                             f.Fault("new", (NOW-10)*1000000, BOOT, "private", "hardware", "secret"),
                             f.Fault("future", (NOW+1)*1000000, BOOT, "private", "hardware", "secret")],
                            now=NOW)
                path = directory / "summary.json"
                self.assertTrue(f.publish_fault_summary(store, path=path, now=NOW))
                self.assertEqual(json.loads(path.read_text()), {
                    "schema":"gway-remote/fault-summary/v1", "node":"gway-001",
                    "observed_at_epoch": NOW, "window_seconds":900, "fault_count":1})
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                self.assertFalse(f.publish_fault_summary(store, path=directory/"missing"/"summary.json", now=NOW))
            finally:
                store.close()

if __name__=="__main__":
    unittest.main()
