import json
import subprocess
import unittest
from unittest.mock import patch

from gway_remote.mobile import csms_view


class MobileCsmsViewTests(unittest.TestCase):
    @patch("gway_remote.mobile.subprocess.run")
    @patch("gway_remote.mobile.Path.is_file", return_value=True)
    @patch("gway_remote.mobile.shutil.which", return_value="/approved/ocpp-csms")
    def test_chargers_alias_uses_read_only_cps(self, _which, _installed, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="one charger")
        self.assertEqual(csms_view({"view": "chargers"})["output"], "one charger")
        self.assertEqual(run.call_args.args[0][3:], ["cps"])

    @patch("gway_remote.mobile.subprocess.run")
    @patch("gway_remote.mobile.Path.is_file", return_value=True)
    @patch("gway_remote.mobile.shutil.which", return_value="/approved/ocpp-csms")
    def test_events_cards_use_bounded_structured_contract(self, _which, _installed, run):
        events = [{"id": 3, "at": "2026-12-03T08:04:05.987Z", "action": "Heartbeat"}]
        payload = {"schema": "ocpp-csms/events/v1", "data": {"events": events}}
        run.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(payload))
        self.assertEqual(csms_view({"view": "events", "format": "cards"})["payload"], payload)
        self.assertEqual(run.call_args.args[0][3:], ["events", "--limit", "50", "--json"])
        payload["schema"] = "ocpp-csms/events-raw/v1"
        run.return_value.stdout = json.dumps(payload)
        with self.assertRaisesRegex(RuntimeError, "csms_invalid_response"):
            csms_view({"view": "events", "format": "cards"})

    @patch("gway_remote.mobile.subprocess.run")
    def test_no_node_or_arbitrary_command_in_local_adapter(self, run):
        for args in ({"view": "reset"}, {"view": "cps"}, {"view": "events", "format": "--raw"},
                     {"view": "events", "node": "gway-005"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                csms_view(args)
        run.assert_not_called()
