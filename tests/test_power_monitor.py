import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from gway_remote import power_monitor as pm


class PowerTests(unittest.TestCase):
    def test_disk(self):
        self.assertEqual(pm.disk_delta([0]*10, [2,0,0,10,3,0,0,20,0,25], 2000),
                         {"io_busy_permille":12, "io_mean_us":6000, "read_mean_us":5000,
                          "write_mean_us":6666, "queue_milli":None})
        self.assertEqual(pm.disk_delta([1]*10, [0]*10, 1), {})

    def sample(self):
        return pm.summary([dict(flags=1, uv=1, watchdog_s=3, io_pending=2),
                           dict(flags=65536, uv=0, watchdog_s=12, io_pending=0)], 22, 1056)

    def test_extrema(self):
        data = pm.validate(self.sample())
        self.assertEqual((data["flags"], data["uv"], data["watchdog_s"]), (65537, 1, 3))
        self.assertEqual(data["missing"], 0)
        self.assertIsNone(data["usb1"])
        self.assertEqual(pm.summary([{}], 1, None)["missing"], 1)

    def test_bounded_data(self):
        for extra in [dict(path="/"), dict(epoch=False), dict(samples=152),
                      dict(usb1=-1), dict(uv=10), dict(flags="1"), dict(boot=None)]:
            with self.assertRaises(ValueError):
                pm.validate({**self.sample(), **extra})

    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as d, patch.object(pm, "runtime", return_value=Path(d)):
            pm.save(Path(d), "summary.json", self.sample())
            self.assertEqual(pm.read_snapshot()["rsts"], 1056)
            path = Path(d) / "summary.json"
            os.utime(path, (1,1))
            with self.assertRaises(ValueError):
                pm.read_snapshot()
            path.unlink()
            path.symlink_to("/dev/null")
            with self.assertRaises(OSError):
                pm.read_snapshot()


class WatchtowerTests(unittest.TestCase):
    def test_pinned_scope_and_correlation(self):
        from unittest.mock import Mock
        from gway_remote import periodic_execution_health as health
        execution = Mock()
        execution.relay.transport.transports = {pm.NODE: object()}
        sample = pm.summary([{}], 1, None)
        with patch.object(health, "pinned_transport") as pinned:
            transport = pinned.return_value
            def receipt(payload):
                self.assertEqual(set(payload), {"node", "operation", "request_id"})
                self.assertEqual(payload["operation"], "power_summary")
                return dict(node=pm.NODE, request_id=payload["request_id"], summary=sample)
            transport.invoke.side_effect = receipt
            self.assertEqual(health.collect_power(execution), sample)
            execution._current_eligibility.assert_called_once_with(pm.NODE)
            transport.invoke.side_effect = None
            transport.invoke.return_value = dict(node=pm.NODE, request_id="wrong", summary=sample)
            with self.assertRaises(ValueError):
                health.collect_power(execution)
            transport.invoke.side_effect = receipt
            sample["epoch"] = 1
            with self.assertRaises(ValueError):
                health.collect_power(execution)
            execution.enabled = False
            self.assertIsNone(health.collect_power(execution))

    def test_relay_only(self):
        from unittest.mock import patch
        from gway_remote import node_exec_protocol as protocol
        raw = b'{"operation":"power_summary","node":"gway-001","request_id":"1234567890abcdef1234567890abcdef"}'
        with patch.object(protocol, "require_account"), patch.object(pm, "read_snapshot", return_value={}) as read:
            with self.assertRaises(PermissionError):
                protocol.serve_one(raw, hostname=pm.NODE)
            read.assert_not_called()
            self.assertEqual(protocol.serve_one(raw, hostname=pm.NODE, trusted_relay=True)["summary"], {})


class StorageTests(unittest.TestCase):
    def test_idle_queue_and_reset(self):
        row = pm.disk_delta([0]*11, [0,0,0,0,2,0,0,10,0,20,6000], 2000)
        self.assertEqual(row["queue_milli"], 3000)
        self.assertIsNone(row["read_mean_us"])
        self.assertEqual(row["write_mean_us"], 5000)
        self.assertEqual(pm.disk_delta([0]*11, [0]*11, 0), {})
        self.assertIsNone(pm.disk_delta([0]*11, [0]*11, 2000)["write_mean_us"])

    def test_processes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"9999999"
            p.mkdir()
            (p/"stat").write_text("9999999 (some) name) S " + "0 "*18 + "123")
            (p/"io").write_text("read_bytes: 5\nwrite_bytes: 12\n")
            old, skipped, truncated = pm.process_snapshot(Path(d))
            self.assertEqual((skipped, truncated), (0, False))
            (p/"io").write_text("read_bytes: 6\nwrite_bytes: 16\n")
            new = pm.process_snapshot(Path(d))[0]
            self.assertEqual(pm.top_io(old, new), [dict(pid=9999999, start_ticks=123,
                comm="some__name", read_bytes=1, write_bytes=4)])
            self.assertFalse(pm.top_io(new, old))
            self.assertFalse(pm.top_io(old, {(9999999,124,"some__name"):(100,200)}))
            self.assertTrue(pm.process_snapshot(Path(d), 0)[2])
            (p/"io").unlink()
            self.assertEqual(pm.process_snapshot(Path(d))[1], 1)

    def test_mmc(self):
        with patch.object(pm.subprocess, "run") as run:
            run.return_value.stdout = (b"123.2 kernel: mmc0: timeout secret\n"
                                       b"124.3 kernel: usb error\n"
                                       b"125.4 kernel: mmcblk0: ready\n"
                                       b"126.5 kernel: I/O error dev mmcblk0p2\n")
            batch = pm.mmc_events(120,150)
            self.assertEqual(batch["count"], 2)
            self.assertNotIn("secret", str(batch))
            self.assertEqual(batch["recent"][0]["epoch"], 123)
            run.return_value.stdout = b"line\n"*65
            self.assertTrue(pm.mmc_events(120,150)["truncated"])
            run.side_effect = PermissionError()
            self.assertIsNone(pm.mmc_events(120,150)["count"])

    def test_pressure_and_legacy_contract(self):
        obs = pm.IOObserver()
        obs.cursor = 100
        with patch.object(pm, "pressure", side_effect=[None,(0,0),(500000,200000)]), \
                patch.object(pm, "process_snapshot", return_value=({}, 7, False)), \
                patch.object(pm, "mmc_events", return_value={"count":0}):
            rows = [dict(obs.sample(i,i+100), epoch=i+100) for i in (1,29,31)]
        self.assertFalse(rows[0]["psi_available"])
        self.assertEqual(rows[1]["process_io"]["skipped"], 7)
        self.assertEqual(rows[-1]["psi_full_permille"], 100)
        report = pm.io_report(rows, 3)
        self.assertEqual(report["peaks"]["psi_some_permille"], dict(value=250, epoch=131))
        self.assertEqual(report["mmc"], [{"count":0}])
        self.assertEqual(set(pm.validate(pm.summary(rows, 3, None))), pm.KEYS)
        self.assertNotIn("process_io", pm.summary(rows, 3, None))
