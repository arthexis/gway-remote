import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock
from gway_remote.mail_service import MailService, MailPolicy, MailDenied


class MailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "mail.sqlite"
        policy = MailPolicy("sender@example.invalid", frozenset({"to@example.invalid"}),
                            frozenset({"recovery"}), hourly_limit=1)
        self.send = Mock(return_value=True)
        self.svc = MailService(self.path, {"app": policy, "other": policy}, self.send, clock=lambda: 1000)
        self.payload = dict(schema=1, request_id="a"*32, purpose="recovery",
                            recipient="to@example.invalid", subject="Fixture",
                            body="fixture-private-body", expires_at=1100)

    def test_dedup_and_isolation(self):
        for _ in range(2):
            self.assertEqual(self.svc.submit("app", self.payload)["state"], "accepted")
        self.send.assert_called_once()
        self.assertEqual(self.svc.receipt("other", "a"*32)["state"], "not_found")
        self.assertNotIn(b"fixture-private-body", self.path.read_bytes())

    def test_deny(self):
        for change in ({"recipient":"wrong@example.invalid"}, {"purpose":"arbitrary"},
                       {"expires_at":999}, {"subject":"a\nb"}, {"sender":"fake"}):
            with self.assertRaises(MailDenied):
                self.svc.submit("app", dict(self.payload, **change))
        with self.assertRaises(MailDenied):
            self.svc.submit("unknown", self.payload)
        self.send.assert_not_called()

    def test_uncertain_and_quota(self):
        self.send.side_effect = TimeoutError()
        for _ in range(2):
            self.assertEqual(self.svc.submit("app", self.payload)["state"], "uncertain")
        self.send.assert_called_once()
        with self.assertRaises(MailDenied):
            self.svc.submit("app", dict(self.payload, request_id="b"*32))
