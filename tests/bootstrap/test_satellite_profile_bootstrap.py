"""Hermetic checks for the opt-in #1055 bootstrap composition."""
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit

from gway_remote.bootstrap_script import (
    SATELLITE_PROFILE, SATELLITE_REMOTE, SATELLITE_CSMS, SATELLITE_REPORTS,
    render_bootstrap_script, satellite_install_script,
)
from gway_remote.watchtower_enrollment_ledger import Ledger, EnrollmentRejected

ORIGIN = "https://register.gelectriic.com"
DEVICE = "gway-003"
SECRET = "a" * 43
KEY = "A" * 43 + "="


class TestSatelliteProfileBootstrap(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.sqlite"
        self.ledger = Ledger(self.path, network="10.90.0.0/24", gateway="10.90.0.1")

    def issue(self, **kwargs):
        return self.ledger.register(DEVICE, public_url=ORIGIN, **kwargs)

    def activate_fixture(self):
        with self.ledger._transaction() as conn:
            conn.execute(
                "INSERT INTO devices(device,public_key,address,state,operation_id) VALUES(?,?,?,?,?)",
                (DEVICE, KEY, "10.90.0.3", "active", "test"),
            )

    def test_session_bound_profile_and_completion(self):
        issued = self.issue(profile=SATELLITE_PROFILE)
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        self.assertEqual(self.ledger.bootstrap_session(secret)["profile"], SATELLITE_PROFILE)
        # A matching active device alone is not sufficient for a profile ACK.
        self.activate_fixture()
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE)
        with self.ledger._transaction() as conn:
            conn.execute("DELETE FROM devices WHERE device=?", (DEVICE,))
        enrollment = self.ledger.reserve(device=DEVICE, public_key=KEY, token=secret, occupied=[])
        self.ledger.advance(enrollment.operation_id, "committed")
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(secret, DEVICE, KEY)
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE))
        self.assertFalse(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.bootstrap_session(secret)
        with self.assertRaises(ValueError):
            self.issue(profile=SATELLITE_PROFILE)

    def test_no_profile_escalation_and_repair_unchanged(self):
        issued = self.issue()
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        self.assertIsNone(self.ledger.bootstrap_session(secret).get("profile"))
        self.activate_fixture()
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE)
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY))
        for options in ({"repair_host_identity": True}, {"replace": True}):
            with self.assertRaises(ValueError):
                self.issue(profile=SATELLITE_PROFILE, **options)
        with self.assertRaises(ValueError):
            self.ledger.register("gway-004", public_url=ORIGIN, profile=SATELLITE_PROFILE)

    def test_old_schema_migration_preserves_session(self):
        issued = self.issue()
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        with sqlite3.connect(self.path) as conn:
            conn.execute("ALTER TABLE bootstrap_sessions DROP COLUMN profile")
        migrated = Ledger(self.path, network="10.90.0.0/24", gateway="10.90.0.1")
        self.assertIsNone(migrated.bootstrap_session(secret).get("profile"))

    def test_render_is_explicit_and_shell_valid(self):
        plain = render_bootstrap_script(SECRET, DEVICE, KEY).decode()
        repair = render_bootstrap_script(SECRET, DEVICE, KEY, repair_host_identity=True).decode()
        profile = render_bootstrap_script(SECRET, DEVICE, KEY, profile=SATELLITE_PROFILE).decode()
        for script in (plain, repair, profile, satellite_install_script()):
            subprocess.run(["sh", "-n"], input=script, text=True, check=True)
        for script in (plain, repair):
            self.assertNotIn("provision-satellite.yml", script)
            self.assertNotIn("ocpp-satellite-v1", script)
        for pin in (SATELLITE_REMOTE, SATELLITE_CSMS, SATELLITE_REPORTS):
            self.assertIn(pin, profile)
        self.assertIn('runuser -u "$operator"', profile)
        self.assertIn("provision-satellite.yml", profile)
        self.assertIn(',"profile":"ocpp-satellite-v1"', profile)
        self.assertLess(profile.index("provision-satellite.yml"), profile.index("/complete"))
        self.assertNotIn(SECRET, satellite_install_script())
        for node, repair in (("gway-004", False), (DEVICE, True)):
            with self.assertRaises(ValueError):
                render_bootstrap_script(SECRET, node, KEY, profile=SATELLITE_PROFILE,
                                        repair_host_identity=repair)


if __name__ == "__main__":
    unittest.main()
