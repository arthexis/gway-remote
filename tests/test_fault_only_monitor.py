import unittest
from gway_remote.power_monitor import fault_reasons, FaultGate
from gway_remote.storage_observer import storage_fault

class FaultOnlyTests(unittest.TestCase):
    def test_normal_sample(self):
        self.assertEqual(fault_reasons(dict(read_mean_us=1000,write_mean_us=5000,watchdog_s=12,flags=0x10000,uv=0,usb1=10),{"usb1":10}),{})
        self.assertEqual(fault_reasons({"usb1":10},{}),{})
    def test_faults(self):
        r=fault_reasons(dict(read_mean_us=2000000,write_mean_us=10580000,watchdog_s=6,flags=1,uv=1,usb1=11,mmc={"count":1}),{"usb1":10})
        self.assertEqual(set(r),{"read_mean_us","write_mean_us","watchdog_s","flags","uv","usb1","mmc_count"})
    def test_gate(self):
        g=FaultGate()
        self.assertFalse(g.emit({},0))
        self.assertTrue(g.emit({"write":1},1))
        self.assertFalse(g.emit({"write":2},2))
        self.assertTrue(g.emit({"write":2,"read":1},3))
        self.assertFalse(g.emit({},4))
        self.assertTrue(g.emit({"write":1},5))
        self.assertFalse(g.emit({"write":1},64))
        self.assertTrue(g.emit({"write":1},65))
    def test_root_latency(self):
        left=[0]*11; right=[0]*11
        right[4]=1;right[7]=10580
        self.assertEqual(storage_fault(left,right,2000),{"write_mean_us":10580000})
        self.assertEqual(storage_fault(right,left,2000),{})
        self.assertEqual(storage_fault(left,left,2000),{})
        self.assertEqual(storage_fault(None,right,2000),{})

if __name__=="__main__":
    unittest.main()
