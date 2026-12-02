"""The notification CLI uses the existing validated feed contract."""
import unittest
import subprocess
import sys
from unittest.mock import Mock

from gway_remote.notify_cli import main
from gway_remote.activity_feed_cli import build_event
from gway_remote.activity_feed import validate_event
from argparse import Namespace


class NotifyCliTests(unittest.TestCase):
    def test_entrypoint_help_is_available_without_credentials(self):
        result = subprocess.run([sys.executable, '-m', 'gway_remote', 'notify', '--help'],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('gway-remote notify', result.stdout)
        self.assertIn('--message', result.stdout)
        self.assertIn('--severity', result.stdout)

    def test_routes_explicit_event_without_network(self):
        enqueue = Mock(return_value=0)
        self.assertEqual(main(["Build done", "--message", "CI green", "--severity", "success",
                               "--id", "build-42", "--time", "2026-12-02T12:00:00Z"],
                              enqueue=enqueue), 0)
        enqueue.assert_called_once_with([
            "--type=notification.requested", "--category=notification", "--severity=success",
            "--summary=CI green", "--id=build-42", "--time=2026-12-02T12:00:00Z", "--", "Build done"])

    def test_preserves_literal_arguments_and_failure(self):
        enqueue = Mock(return_value=1)
        self.assertEqual(main(["--message=-literal", "--", "-title"], enqueue=enqueue), 1)
        self.assertEqual(enqueue.call_args.args[0][-3:], ["--summary=-literal", "--", "-title"])

    def test_event_contract(self):
        args = Namespace(json=None, title="Build done", summary="CI green",
                         category="notification", severity="success", node=None,
                         repo=None, url=None, commit=None, issue=None, pr=None,
                         id="build-42", time="2026-12-02T12:00:00Z", type="notification.requested")
        event = build_event(args, {"source": "/nodes/gway-001", "node": "gway-001"})
        self.assertEqual(validate_event(event), event)
        self.assertEqual(event["data"]["category"], "notification")
        self.assertEqual(event["type"], "notification.requested")


class NotifyGrantTests(unittest.TestCase):
    def test_abb_only_receives_explicit_notification_grant(self):
        from gway_remote.activity_feed_provision import grant
        from gway_remote.activity_feed_provision_node import config_for
        with self.assertRaises(ValueError):
            grant("ocpp-abb-1", [])
        with self.assertRaises(ValueError):
            grant("ocpp-abb-1", ["arthexis/ocpp-csms"], notifications=True)
        policy = grant("ocpp-abb-1", [], notifications=True)
        self.assertEqual(policy["types"], ["feed.provisioned", "notification.requested"])
        self.assertEqual(policy["repositories"], [None])
        self.assertEqual(policy["nodes"], ["ocpp-abb-1"])
        self.assertEqual(config_for("ocpp-abb-1", "a"*24, "/tmp/token")["source"], policy["source"])

    def test_existing_grant_extension_preserves_other_authority(self):
        from gway_remote.activity_feed_provision import grant, enable_notifications
        principal = "a"*24
        policy = grant("gway-001", ["arthexis/gway-remote"])
        other = grant("gway-005", ["arthexis/gway-remote"])
        old = {principal: policy, "b"*24: other}
        save = Mock()
        self.assertTrue(enable_notifications("gway-001", read=lambda: old, save=save)["changed"])
        updated = save.call_args.args[0]
        self.assertEqual(updated["b"*24], other)
        self.assertEqual(updated[principal], {**policy, "types": policy["types"]+["notification.requested"]})
        save.reset_mock()
        self.assertFalse(enable_notifications("gway-001", read=lambda: updated, save=save)["changed"])
        save.assert_not_called()
        with self.assertRaises(PermissionError):
            enable_notifications("gway-005", read=lambda: old, save=save)
