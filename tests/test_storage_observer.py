from pathlib import Path
import tempfile
import unittest

from gway_remote import storage_observer as obs


class ObserverTests(unittest.TestCase):
    def test_vm(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"vmstat"
            p.write_text("nr_dirty 25\nnr_writeback 14\nother 200\n")
            data = obs.vmstat(p)
            self.assertEqual(data["nr_dirty"], 25)
            self.assertEqual(data["nr_writeback"], 14)
            self.assertIsNone(data["nr_written"])
            self.assertNotIn("other", data)

    def test_scan(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            unit = root/"foo.service"
            unit.mkdir()
            p = root/"9876543"
            p.mkdir()
            (p/"stat").write_text("9876543 (some) name) S " + "0 "*18 + "123")
            (p/"status").write_text("Uid: 0 0 0 0\nCapEff: 0\n")
            (p/"cgroup").write_text("0::/system.slice/foo.service")
            def sample(n):
                (p/"io").write_text(f"write_bytes: {n}")
                (unit/"io.stat").write_text(f"8:0 wbytes=800\n179:0 wbytes={n*2}\n")
                return obs.scan("179:0",root,root)
            a,b = sample(4),sample(20)
            report = obs.report(a,b)
            self.assertEqual(report["services"], [("foo.service",32)])
            first = report["privileged"][0]
            self.assertEqual(first["unit_sd_bytes"],32)
            self.assertEqual(first["all_devices_bytes"],16)
            self.assertEqual(first["comm"],"some__name")
            self.assertFalse(obs.report(b,a)["privileged"])
            (p/"stat").write_text("9876543 (some) name) S " + "0 "*18 + "124")
            self.assertFalse(obs.report(a,sample(21))["privileged"])
            (p/"io").unlink()
            self.assertEqual(obs.scan("179:0",root,root)[2]["skipped"],1)

    def test_no_device_claim(self):
        key = (22,2,1001,True,"task",None)
        data = obs.report(({}, {key:1},{}), ({},{key:9},{}))
        self.assertIsNone(data["privileged"][0]["unit_sd_bytes"])
        self.assertEqual(data["other"],[])
