import unittest
from unittest.mock import Mock

from gway_remote.mobile import node_notification


class NodeNotificationContractTests(unittest.TestCase):
    def setUp(self):
        self.lcd = Mock()
        self.sound = Mock()

    def send(self, request):
        return node_notification(request, node_identity=lambda: "gway-001",
                                 queue_lcd=self.lcd, play_sound=self.sound)

    def test_one_request_has_distinct_queue_and_delivery_results(self):
        payload = {"line1": "Test fixture", "line2": "No device"}
        result = self.send({"node": "gway-001", "lcd": payload, "sound": "notice"})
        self.lcd.assert_called_once_with(payload)
        self.sound.assert_called_once_with({"sound": "notice"})
        self.assertEqual(result, {"origin": "gway-001", "destination": "gway-001",
                                  "lcd": "queued", "sound": "played"})

    def test_preflight_refuses_forwarding_and_invalid_mixed_arguments(self):
        for args in ({"node": "gway-002", "sound": "ok"},
                     {"node": "gway-001", "lcd": {"line1": "hello", "line2": ""}, "sound": "--unsafe"},
                     {"node": "gway-001", "lcd": {"line1": "é", "line2": ""}, "sound": "ok"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.send(args)
        self.lcd.assert_not_called()
        self.sound.assert_not_called()

    def test_partial_failure_never_claims_both_actions_delivered(self):
        self.sound.side_effect = RuntimeError("secret diagnostic")
        result = self.send({"node": "gway-001", "lcd": {"line1": "Hello", "line2": ""}, "sound": "ok"})
        self.assertEqual((result["lcd"], result["sound"]), ("queued", "failed"))
        self.assertNotIn("secret", str(result))
