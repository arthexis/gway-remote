"""The notification CLI uses the existing validated feed contract."""
import unittest
from unittest.mock import Mock

from gway_remote.notify_cli import main
from gway_remote.activity_feed_cli import build_event
from gway_remote.activity_feed import validate_event
from argparse import Namespace


class NotifyCliTests(unittest.TestCase):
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
