"""Credential-only bootstrap: exercise real host signatures, no live secrets."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from gway_remote.bootstrap_collector import authorized_config, signed_message
from gway_remote.bootstrap_script import (
    COLLECTOR_CONTINUATION, SATELLITE_PROFILE, SATELLITE_PROFILE_V2,
    render_bootstrap_script,
)
from gway_remote.watchtower_enrollment_ledger import Ledger, EnrollmentRejected

ORIGIN = "https://register.gelectriic.com"
DEVICE = "gway-003"
KEY = "A" * 43 + "="
FAKE_CONFIG = {"source_id": DEVICE, "endpoint": "https://collector.gelectriic.com/api/replication",
               "token": "test_" + "x" * 48}


class CollectorBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.ledger = Ledger(self.path / "ledger.sqlite", network="10.90.0.0/24", gateway="10.90.0.1")
        self.key = self.path / "host"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        self.public = " ".join(self.key.with_suffix(".pub").read_text().split()[:2])

    @staticmethod
    def bearer(issued):
        return urlsplit(issued["url"]).path.rsplit("/", 1)[1]

    def enroll(self, profile=SATELLITE_PROFILE_V2):
        bearer = self.bearer(self.ledger.register(DEVICE, public_url=ORIGIN, profile=profile))
        operation = self.ledger.reserve(device=DEVICE, public_key=KEY, token=bearer,
                                        occupied=[], ssh_host_key=self.public)
        self.ledger.advance(operation.operation_id, "committed")
        return bearer

    def sign(self, secret, *, device=DEVICE, public_key=KEY):
        return subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", "gway-collector-bootstrap-v1"],
            input=signed_message(secret, device, public_key), check=True, capture_output=True,
        ).stdout.decode("ascii")

    def test_fresh_delivery_requires_committed_attested_peer_and_real_signature(self):
        secret = self.enroll()
        with patch("gway_remote.bootstrap_collector.load_staged_config", return_value=FAKE_CONFIG) as load:
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, KEY, "invalid")
            load.assert_not_called()
            self.assertEqual(authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret)), FAKE_CONFIG)
            self.assertEqual(authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret)), FAKE_CONFIG)
            self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE_V2))
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret))

    def test_continuation_does_not_create_invitation_or_mutate_existing_identity(self):
        old = self.enroll(SATELLITE_PROFILE)
        def evidence():
            with sqlite3.connect(self.ledger.path) as db:
                return [db.execute("SELECT * FROM " + table).fetchall()
                        for table in ("devices", "host_identities", "invitations", "operations")]
        before = evidence()
        secret = self.bearer(self.ledger.register_collector_continuation(DEVICE, minutes=15, public_url=ORIGIN))
        self.assertEqual(self.ledger.bootstrap_session(secret)["profile"], COLLECTOR_CONTINUATION)
        self.assertEqual(before, evidence())
        with self.assertRaises(EnrollmentRejected):
            self.ledger.reserve(device=DEVICE, public_key=KEY, token=secret, occupied=[])
        with self.assertRaises(EnrollmentRejected):
            self.ledger.bootstrap_session(old)
        with patch("gway_remote.bootstrap_collector.load_staged_config", return_value=FAKE_CONFIG):
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(old))
            self.assertEqual(authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret)), FAKE_CONFIG)
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=COLLECTOR_CONTINUATION))
        self.assertEqual(before, evidence())

    def test_expired_revoked_or_wrong_peer_cannot_fetch(self):
        secret = self.enroll()
        with patch("gway_remote.bootstrap_collector.load_staged_config") as load:
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, "B" * 43 + "=", self.sign(secret))
            with sqlite3.connect(self.ledger.path) as db:
                db.execute("UPDATE bootstrap_sessions SET expires_at='2000-01-01'")
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret))
            replacement = self.ledger.register_collector_continuation(DEVICE, minutes=15, public_url=ORIGIN)
            self.ledger.revoke_bootstrap(replacement["id"])
            revoked = self.bearer(replacement)
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, revoked, DEVICE, KEY, self.sign(revoked))
            load.assert_not_called()

    def test_continuation_requires_existing_enrollment_and_does_not_install(self):
        with self.assertRaises(ValueError):
            self.ledger.register_collector_continuation(DEVICE, minutes=15, public_url=ORIGIN)
        old = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=SATELLITE_PROFILE).decode()
        full = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=SATELLITE_PROFILE_V2).decode()
        resume = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=COLLECTOR_CONTINUATION).decode()
        for script in (old, full, resume):
            subprocess.run(["sh", "-n"], input=script, text=True, check=True)
            self.assertNotIn(FAKE_CONFIG["token"], script)
        self.assertNotIn("client.py\" collector", old)
        self.assertLess(full.index("scripts/provision-satellite.sh"), full.index("client.py\" collector"))
        self.assertLess(full.index("client.py\" collector"), full.index("/complete"))
        self.assertIn("client.py\" collector", resume)
        self.assertNotIn("client.py\" bootstrap", resume)
        self.assertNotIn("apt-get install", resume)
        self.assertNotIn("provision-satellite.sh", resume)
        self.assertLess(resume.index("client.py\" collector"), resume.index("/complete"))
