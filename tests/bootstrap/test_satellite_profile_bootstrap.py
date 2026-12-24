"""Hermetic checks for the opt-in #1055 bootstrap composition."""
from pathlib import Path
import os
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit

from gway_remote.bootstrap_script import (
    SATELLITE_PROFILE, SATELLITE_REMOTE, SATELLITE_CSMS, SATELLITE_REPORTS,
    SATELLITE_PROFILE_V2, SATELLITE_REMOTE_V2, render_bootstrap_script, satellite_install_script,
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

    def test_v2_session_is_distinct_and_cannot_relabel_v1(self):
        issued = self.issue(profile=SATELLITE_PROFILE)
        old = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        old_script = render_bootstrap_script(SECRET, DEVICE, KEY, profile=SATELLITE_PROFILE).decode()
        new_script = render_bootstrap_script(SECRET, DEVICE, KEY, profile=SATELLITE_PROFILE_V2).decode()
        self.assertIn(SATELLITE_REMOTE, old_script)
        self.assertNotIn(SATELLITE_REMOTE_V2, old_script)
        self.assertIn(SATELLITE_REMOTE_V2, new_script)
        self.assertNotIn(SATELLITE_REMOTE, new_script)
        self.assertIn('--profile ocpp-satellite-v2', new_script)
        self.assertEqual(self.ledger.bootstrap_session(old)["profile"], SATELLITE_PROFILE)
        issued = self.issue(profile=SATELLITE_PROFILE_V2)
        new = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        self.assertEqual(self.ledger.bootstrap_session(new)["profile"], SATELLITE_PROFILE_V2)
        enrollment = self.ledger.reserve(device=DEVICE, public_key=KEY, token=new, occupied=[])
        self.ledger.advance(enrollment.operation_id, "committed")
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(new, DEVICE, KEY, profile=SATELLITE_PROFILE)
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(new, DEVICE, KEY, profile=SATELLITE_PROFILE_V2)
        subprocess.run(["sh", "-n"], input=new_script, text=True, check=True)
        self.assertIn('install -d -m 0700 -o "$operator" "$workspace/source"', new_script)
        self.assertIn('rm -rf --one-file-system -- "$workspace"', new_script)
        self.assertIn('workspace="$(mktemp -d)"', new_script)
        self.assertNotIn(SECRET, satellite_install_script(SATELLITE_PROFILE_V2))
        self.assertNotIn('rev-parse HEAD', satellite_install_script(SATELLITE_PROFILE_V2))
        self.assertIn('checkout -q --detach "$2"', new_script)
        self.assertIn("sh scripts/provision-satellite.sh --apply", new_script)
        self.assertNotIn("ansible-playbook", satellite_install_script(SATELLITE_PROFILE_V2))
        self.assertLess(new_script.index("scripts/provision-satellite.sh"), new_script.index('client.py" collector'))
        self.assertIn("ansible-playbook", satellite_install_script(SATELLITE_PROFILE))
        self.assertIn('rev-parse HEAD', satellite_install_script(SATELLITE_PROFILE))

    def test_fresh_policy_readable_with_private_umask(self):
        from gway_remote import wireguard_satellite as client
        path = Path(self.temp.name) / "policy" / "executor-identity.json"
        lstat = Path.lstat
        def root_owned(value):
            info = lstat(value)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
        old = os.umask(0o077)
        try:
            with patch.object(client.os, "geteuid", return_value=0), \
                 patch.object(client, "_existing_executor", return_value="operator"), \
                 patch.object(Path, "lstat", root_owned):
                self.assertTrue(client.persist_executor_user("operator", policy=path))
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o755)
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        finally:
            os.umask(old)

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


def test_v5_uses_immutable_reviewed_composition_and_preserves_v4():
    from gway_remote.bootstrap_script import (
        SATELLITE_PROFILE_V4, SATELLITE_PROFILE_V5, SATELLITE_REMOTE_V5,
        SATELLITE_CSMS_V5, SATELLITE_REPORTS_V3, remote_revision,
    )
    for node in ("gway-003", "gway-006"):
        old = render_bootstrap_script(SECRET, node, KEY, profile=SATELLITE_PROFILE_V4).decode()
        new = render_bootstrap_script(SECRET, node, KEY, profile=SATELLITE_PROFILE_V5).decode()
        subprocess.run(["sh", "-n"], input=new, text=True, check=True)
        assert "--apply-read-provider" not in old
        assert SATELLITE_CSMS_V5 not in old and SATELLITE_REMOTE_V5 not in old
        assert "--apply-read-provider" in new
        assert "--managed-enrollment" in new
        assert "--profile ocpp-satellite-v5" in new
        assert SATELLITE_CSMS_V5 in new and SATELLITE_REPORTS_V3 in new
        assert remote_revision(SATELLITE_PROFILE_V5) == SATELLITE_REMOTE_V5
        assert SATELLITE_REMOTE_V5 in new
        assert new.index("curl -fsSI") < new.index("--apply-read-provider")
        assert "ocpp_csms_mcp_deployment_checkout" not in new
    with tempfile.TemporaryDirectory() as folder:
        ledger = Ledger(Path(folder) / "ledger.sqlite", network="10.90.0.0/24", gateway="10.90.0.1")
        issued = ledger.register(DEVICE, public_url=ORIGIN, profile=SATELLITE_PROFILE_V5)
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        assert ledger.bootstrap_session(secret)["profile"] == SATELLITE_PROFILE_V5
