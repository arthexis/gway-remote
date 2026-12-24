import io
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from email.message import Message

from gway_remote.activity_feed import ActivityFeedStore
from gway_remote.activity_feed_http import ActivityFeedAPI
from gway_remote import mobile_feed_push as push
from gway_remote import notify_cli


class MobileFeedPushTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        private = Path(tmp) / "push"
        private.mkdir(mode=0o700)
        self.now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        self.store = ActivityFeedStore(Path(tmp) / "feed.db", clock=lambda: self.now)
        self.send = Mock(return_value="sent")
        self.relay = push.PushRelay(private / "installs.db", self.store, self.send,
                                    clock=lambda: self.now.timestamp())
        self.nonce, self.token = "a" * 32, "token_" + "a" * 32
        self.policy = {"p": {"enabled": True, "source": "/nodes/gway-001", "nodes": ["gway-001"],
                             "repositories": [None], "types": ["notification.requested"]}}
        self.feed = ActivityFeedAPI(self.store, None, lambda: self.policy)

    def event(self, number, title="MUD watch", source="/nodes/gway-001", summary="Message from --remote"):
        return {"specversion": "1.0", "source": source, "id": str(number),
                "type": "notification.requested", "time": self.now.isoformat(),
                "data": {"title": title, "summary": summary, "category": "notification",
                         "severity": "info", "node": "gway-001"}}

    def test_accepted_watch_retains_custom_message_and_sends_only_opaque_wake(self):
        self.relay.register(self.nonce, self.token)
        event = self.event(1, summary="Custom text with é and {1}")
        code, receipt = self.feed.publish("p", event)
        self.assertEqual(code, 201)
        self.assertEqual(receipt["event"]["data"]["summary"], "Custom text with é and {1}")
        self.relay.dispatch()
        self.assertEqual(self.feed.publish("p", event)[0], 200)
        self.relay.dispatch()
        self.send.assert_called_once_with(self.token, self.nonce)
        payload = push.envelope("com.arthexis.gwayremote", self.token, self.nonce)["message"]
        self.assertEqual(set(payload["data"]), {"kind", "binding"})
        self.assertNotIn("notification", payload)
        self.assertNotIn("Custom text", json.dumps(payload))

    def test_other_sources_titles_denials_and_history_do_not_trigger_push(self):
        self.feed.publish("p", self.event(1))
        self.relay.register(self.nonce, self.token)
        self.feed.publish("p", self.event(2, title="Other alert"))
        self.store.append(self.event(3, source="/nodes/gway-005"),
                          producer="different", allowed_source="/nodes/gway-005")
        self.policy["p"]["enabled"] = False
        with self.assertRaises(PermissionError):
            self.feed.publish("p", self.event(4))
        self.relay.dispatch()
        self.send.assert_not_called()

    def test_expiration_rotation_and_durable_retry(self):
        self.relay.register(self.nonce, self.token)
        self.feed.publish("p", self.event(1))
        self.send.return_value = "retry"
        self.relay.dispatch()
        self.relay.dispatch()
        self.assertEqual(self.send.call_count, 1)
        self.now += timedelta(seconds=31)
        new = "token_" + "b" * 32
        self.relay.register(self.nonce, new)
        self.send.return_value = "sent"
        self.relay.dispatch()
        self.send.assert_called_with(new, self.nonce)
        self.now += timedelta(hours=25)
        self.feed.publish("p", self.event(2))
        self.relay.dispatch()
        self.assertEqual(self.send.call_count, 2)

    def test_canary_refuses_other_registrations_and_ignores_existing_other_devices(self):
        other = "b" * 32
        other_token = "token_" + "b" * 32
        self.relay.register(other, other_token)
        canary = push.PushRelay(self.relay.path, self.store, self.send,
                                clock=lambda: self.now.timestamp(), canary_binding=self.nonce)
        with self.assertRaises(PermissionError):
            canary.register(other, self.token)
        canary.register(self.nonce, self.token)
        self.feed.publish("p", self.event(1))
        canary.dispatch()
        self.send.assert_called_once_with(self.token, self.nonce)

    def test_canary_binding_fails_closed_if_empty_or_malformed(self):
        for binding in ("", "bad", "A" * 32):
            with self.subTest(binding=binding), self.assertRaises(ValueError):
                push.PushRelay(self.relay.path, self.store, self.send, canary_binding=binding)

    def test_public_proxy_has_only_the_opt_in_exact_registration(self):
        data = Path("ansible/playbooks/watchtower-mobile-feed-route.yml").read_text()
        self.assertIn("gway_mobile_push_proxy_enabled | default(false)", data)
        self.assertIn("location = " + push.PATH, data)

    def call_registration(self, auth, raw, *, authorize, origin=None, path=push.PATH):
        headers = Message()
        if auth:
            headers["Authorization"] = auth
        if origin:
            headers["Origin"] = origin
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw))
        h = SimpleNamespace(headers=headers, path=path, server=SimpleNamespace(mobile_feed_push=self.relay),
                            connection=Mock(), rfile=io.BytesIO(raw))
        with patch.object(push, "_respond", side_effect=lambda _, status, value: (status, value)):
            return push.handle_registration(h, verify=authorize)

    def test_registration_requires_existing_mobile_auth_and_validated_bounded_body(self):
        raw = json.dumps({"binding": self.nonce, "token": self.token}).encode()
        good = Mock(return_value=True)
        self.assertEqual(self.call_registration(None, raw, authorize=good)[0], 401)
        good.assert_not_called()
        self.assertEqual(self.call_registration("Bearer mobile", raw, authorize=lambda _: False)[0], 401)
        self.assertEqual(self.call_registration("Bearer mobile", raw * 20, authorize=good)[0], 400)
        self.assertEqual(self.call_registration("Bearer mobile", raw, authorize=good, origin="https://x")[0], 403)
        self.assertEqual(self.call_registration("Bearer mobile", raw, authorize=good)[0], 200)
        self.feed.publish("p", self.event(1))
        self.relay.dispatch()
        self.send.assert_called_once()

    def test_database_permissions_and_unregistered_cleanup(self):
        self.assertEqual(self.relay.path.stat().st_mode & 0o777, 0o600)
        self.relay.register(self.nonce, self.token)
        self.feed.publish("p", self.event(1))
        self.send.return_value = "invalid"
        self.relay.dispatch()
        self.feed.publish("p", self.event(2))
        self.relay.dispatch()
        self.send.assert_called_once()

    def test_notify_wakes_only_after_durable_enqueue(self):
        order = []
        with patch.object(notify_cli, "wake_mud_watch_flusher", side_effect=lambda: order.append("wake")):
            def queue(_):
                order.append("enqueue")
                return 0
            self.assertEqual(notify_cli.main(["MUD watch", "--message", "Configured"], enqueue=queue), 0)
            self.assertEqual(notify_cli.main(["Build", "--message", "Ready"], enqueue=lambda _: 0), 0)
            self.assertEqual(notify_cli.main(["MUD watch", "--message", "Configured"], enqueue=lambda _: 1), 1)
        self.assertEqual(order, ["enqueue", "wake"])


if __name__ == "__main__":
    unittest.main()
