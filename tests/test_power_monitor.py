import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from gway_remote import power_monitor as pm


class PowerTests(unittest.TestCase):
    def test_disk(self):
        self.assertEqual(pm.disk_delta([0]*10, [2,0,0,10,3,0,0,20,0,25], 2000),
                         {"io_busy_permille":12, "io_mean_us":6000})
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
