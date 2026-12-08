from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gway_remote.activity_feed_canary import _private_session
from gway_remote.android_push_lab import OneAttempt, credential_file, publish_once, TEXT, run


class AndroidPushLabTests(unittest.TestCase):
    def test_unknown_send_is_never_replayed(self):
        sender = Mock(side_effect=TimeoutError)
        once = OneAttempt(sender)
        with self.assertRaises(TimeoutError):
            once("synthetic-token", "a" * 32)
        self.assertEqual(once("synthetic-token", "a" * 32), "retry")
        self.assertFalse(once.accepted)
        sender.assert_called_once()

    def test_credential_preflight_rejects_links_and_group_access(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            f = root / "adc.json"
            f.write_text('{"synthetic":true}')
            f.chmod(0o600)
            self.assertEqual(credential_file(f), f)
            f.chmod(0o640)
            with self.assertRaises(PermissionError):
                credential_file(f)
            f.chmod(0o600)
            alias = root / "alias"
            alias.symlink_to(f)
            with self.assertRaises(PermissionError):
                credential_file(alias)

    def test_wrong_host_fails_before_any_credential_or_phone_access(self):
        with patch("gway_remote.android_push_lab.socket.gethostname", return_value="not-gway-001"), \
             patch("gway_remote.android_push_lab.validate_artifact") as artifact:
            with self.assertRaises(PermissionError):
                run(pr=986, sha="a" * 40, run_id=1, directory="fixture", volumes=(), adc="fixture")
            artifact.assert_not_called()

    def test_synthetic_occurrence_uses_the_real_outbox_and_isolated_tls(self):
        with TemporaryDirectory() as work:
            roots = [Path(work) / name for name in ("central", "producer", "backup")]
            for root in roots:
                root.mkdir(mode=0o700)
            with patch("gway_remote.activity_feed_canary.PORT", 0):
                with _private_session(roots, lab_sender=lambda *_: "sent", lab_binding="a" * 32) as state:
                    self.assertFalse(state["push_ready"]())
                    publish_once(state)
                    rows = state["store"].list_after()["items"]
                    self.assertEqual(len(rows), 1)
                    event = rows[0]["event"]
                    self.assertEqual(event["data"]["summary"], TEXT)
                    self.assertEqual(event["source"], "/nodes/gway-001")
                    self.assertFalse(state["push_ready"]())
            self.assertTrue(all(not list(root.iterdir()) for root in roots))
