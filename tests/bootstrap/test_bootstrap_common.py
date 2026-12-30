"""Bootstrap behavior that is independent of a former application profile."""
from pathlib import Path
import os
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit
from gway_remote.bootstrap_script import render_bootstrap_script, REMOTE_ONLY_PROFILE
from gway_remote.watchtower_enrollment_ledger import Ledger, EnrollmentRejected

ORIGIN = "https://register.gelectriic.com"
DEVICE = "gway-003"
SECRET = "a" * 43
KEY = "A" * 43 + "="

class TestBootstrapCommon(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ledger.sqlite"
        self.ledger = Ledger(self.path, network="10.90.0.0/24", gateway="10.90.0.1")

    def test_old_schema_migration_preserves_session(self):
        issued = self.ledger.register(DEVICE, public_url=ORIGIN)
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        with sqlite3.connect(self.path) as conn:
            conn.execute("ALTER TABLE bootstrap_sessions DROP COLUMN profile")
        migrated = Ledger(self.path, network="10.90.0.0/24", gateway="10.90.0.1")
        self.assertIsNone(migrated.bootstrap_session(secret).get("profile"))

    def test_no_profile_escalation_and_repair_unchanged(self):
        issued = self.ledger.register(DEVICE, public_url=ORIGIN)
        secret = urlsplit(issued["url"]).path.rsplit("/", 1)[1]
        self.assertIsNone(self.ledger.bootstrap_session(secret).get("profile"))
        with self.ledger._transaction() as db:
            db.execute("INSERT INTO devices(device,public_key,address,state,operation_id) VALUES(?,?,?,?,?)",
                       (DEVICE, KEY, "10.90.0.3", "active", "fixture"))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=REMOTE_ONLY_PROFILE)
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY))
        for flags in ({"repair_host_identity":True}, {"replace":True}):
            with self.assertRaises(ValueError):
                self.ledger.register(DEVICE, public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE, **flags)

    def test_render_plain_and_repair_shell_valid(self):
        for kwargs in ({}, {"repair_host_identity":True}):
            script=render_bootstrap_script(SECRET, DEVICE, KEY, **kwargs)
            subprocess.run(["sh","-n"], input=script, check=True)
            self.assertIn(b"trap cleanup EXIT", script)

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

