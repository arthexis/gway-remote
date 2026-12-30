"""Draft catalog tests; only synthetic ledgers, never live enrollment."""
import sqlite3
import base64
import subprocess
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from gway_remote.bootstrap_profiles import BootstrapProfileUnavailable, catalog_sql, select_profile
from gway_remote.bootstrap_script import render_bootstrap_script, REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE
from gway_remote.watchtower_enrollment import Provisioner
from gway_remote.bootstrap_remote_only import signed_message, verify_host_proof, NAMESPACE
from gway_remote.bootstrap_profile_migration import migrate, schema_state
from tests.bootstrap.fakes import MemoryWireGuard
from gway_remote.watchtower_enrollment_ledger import Ledger, EnrollmentRejected


class BootstrapProfileCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Ledger(Path(self.temp.name) / "synthetic.sqlite", network="10.99.0.0/24", gateway="10.99.0.1")

    def test_catalog_has_independent_dimensions_and_explicit_disabled_choices(self):
        with self.ledger._connect() as db:
            self.assertEqual(select_profile(db, "remote-wireguard", "python"), REMOTE_ONLY_PROFILE)
            self.assertEqual(select_profile(db, "remote-only", "python"), PRECONNECTED_PROFILE)
            for profile, implementation in (("remote-only", "rust"),
                                            ("remote-wireguard", "rust"), ("unknown", "python")):
                with self.subTest(profile=profile, implementation=implementation):
                    with self.assertRaises(BootstrapProfileUnavailable):
                        select_profile(db, profile, implementation)
            self.assertEqual(select_profile(db, "windows", "python"), "windows-user-v1")

    def test_catalog_rejection_changes_no_session_or_invitation(self):
        for profile, implementation in (("remote-only", "rust"), ("missing-profile", "python")):
            with self.assertRaises(BootstrapProfileUnavailable):
                self.ledger.register_catalog("gway-014", profile=profile, implementation=implementation,
                                             minutes=15, public_url="https://register.gelectriic.com")
        with self.ledger._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bootstrap_sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM invitations").fetchone()[0], 0)

    def test_managed_wireguard_catalog_uses_reviewed_python_recipe(self):
        result = self.ledger.register_catalog("gway-014", profile="remote-wireguard", implementation="python",
                                              minutes=15, public_url="https://register.gelectriic.com")
        with self.ledger._connect() as db:
            row = db.execute("SELECT profile,selected_profile,implementation FROM bootstrap_sessions WHERE id=?",
                             (result["id"],)).fetchone()
        self.assertEqual(tuple(row), (REMOTE_ONLY_PROFILE, "remote-wireguard", "python"))
        receipt = self.ledger.bootstrap_status("gway-014")[0]
        self.assertEqual(receipt["selected_profile"], "remote-wireguard")
        self.assertEqual(receipt["implementation"], "python")

    def test_migration_retains_old_recipe_rows(self):
        # The real existing-ledger migration is an explicitly controlled future maintenance step.
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE bootstrap_sessions(id TEXT PRIMARY KEY,profile TEXT)")
        db.execute("INSERT INTO bootstrap_sessions VALUES('old','remote-only-v1')")
        db.commit()
        db.executescript(catalog_sql())
        self.assertEqual(db.execute("SELECT * FROM bootstrap_sessions").fetchone(), ('old','remote-only-v1',None,None,None,None))
        self.assertEqual(db.execute("SELECT enabled FROM bootstrap_profiles WHERE profile='remote-only-v1'").fetchone()[0], 0)
        db.close()

    def test_unsupported_renderer_dimensions_fail_closed(self):
        for options in ({"implementation":"rust"},{"connectivity":"existing-wireguard"}):
            with self.assertRaises(BootstrapProfileUnavailable):
                render_bootstrap_script("synthetic", "gway-014", "synthetic", **options)

    def test_preconnected_install_only_does_not_mutate_existing_identity_or_grant(self):
        # All key material and data in this test are temporary synthetic fixtures.
        base = Path(self.temp.name)
        host = base / "host-fixture"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host)], check=True)
        host_public = " ".join(host.with_suffix(".pub").read_text().split()[:2])
        public = base64.b64encode(bytes(range(32))).decode()
        hub = base / "hub.conf"
        hub.write_text("[Interface]\nAddress = 10.99.0.1/24\n")
        provisioner = Provisioner(self.ledger, hub, base / "backups", MemoryWireGuard())
        initial = self.ledger.register("gway-014", profile=REMOTE_ONLY_PROFILE, public_url="https://register.gelectriic.com")
        provisioner.enroll("gway-014", public, initial["url"].rsplit("/",1)[-1], ssh_host_key=host_public)
        self.ledger.revoke_bootstrap(initial["id"])
        from tests.support.ledger_rows import hold_row
        from gway_remote.watchtower_exec_eligibility import DDL
        with self.ledger._transaction() as db:
            db.execute(DDL)
            hold_row(db, "gway-014", host_public, "now", "synthetic-fixture")
        with self.assertRaises(EnrollmentRejected):
            self.ledger.register_catalog("gway-014", profile="remote-only", implementation="python", minutes=15, public_url="https://register.gelectriic.com")
        # Clear the deliberately synthetic fixture, not any production hold.
        with self.ledger._transaction() as db:
            db.execute("DELETE FROM execution_eligibility WHERE device='gway-014'")
        def authority_snapshot():
            with self.ledger._connect() as db:
                result = {}
                for name in ("devices", "host_identities", "operations", "invitations", "execution_eligibility"):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
                        result[name] = [tuple(row) for row in db.execute("SELECT * FROM " + name)]
                return result
        original = authority_snapshot()
        issued = self.ledger.register_catalog("gway-014", profile="remote-only", implementation="python", minutes=15,
                                              public_url="https://register.gelectriic.com")
        token = issued["url"].rsplit("/",1)[-1]
        session = self.ledger.bootstrap_session(token)
        self.assertEqual(session["profile"], PRECONNECTED_PROFILE)
        self.assertEqual(session["existing_public_key"], public)
        script = render_bootstrap_script(token, "gway-014", public, profile=PRECONNECTED_PROFILE,
                    relay_public_key=host_public, client_sha256=session["client_sha256"],
                    connectivity="existing-wireguard", existing_public_key=public)
        subprocess.run(["sh", "-n"], input=script, check=True)
        self.assertNotIn(b'wireguard-tools', script)
        self.assertNotIn(b'client.py" bootstrap', script)
        self.assertIn(b'verify-existing', script)
        self.assertIn(b'--existing-connectivity', script)
        self.assertLess(script.index(b'wg show gway public-key'), script.index(b'apt-get install'))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.preconnected_session_identity(token,"gway-014",base64.b64encode(bytes(range(1,33))).decode())
        with self.ledger._transaction() as db:
            db.execute("UPDATE bootstrap_sessions SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(issued["id"],))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.bootstrap_session(token)
        with self.ledger._transaction() as db:
            db.execute("UPDATE bootstrap_sessions SET expires_at=? WHERE id=?",(issued["expires_at"],issued["id"]))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.reserve(device="gway-014", public_key=public, token=token, occupied=[], ssh_host_key=host_public)
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(token, "gway-014", public, profile=PRECONNECTED_PROFILE, managed_host_key=host_public)
        signature = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(host), "-n", NAMESPACE],
                        input=signed_message(token, "gway-014", public, session["client_sha256"], PRECONNECTED_PROFILE),
                        capture_output=True, check=True).stdout.decode("ascii")
        with self.assertRaises(EnrollmentRejected):
            verify_host_proof(self.ledger, token, "gway-014", public, "invalid signature")
        verified = verify_host_proof(self.ledger, token, "gway-014", public, signature)
        from gway_remote import watchtower_enrollment_http as http, managed_satellite
        handler = http.make_handler(SimpleNamespace(ledger=self.ledger), public_url="https://example.invalid",
                                    wireguard_endpoint="example.invalid:51820")
        request = object.__new__(handler)
        request.path = "/v1/bootstrap/" + token + "/complete"
        payload = json.dumps({"device":"gway-014","public_key":public,"profile":PRECONNECTED_PROFILE,
                              "signature":signature}).encode()
        request.headers = {"Content-Length":str(len(payload))}
        request.rfile = io.BytesIO(payload)
        replies=[]
        request._send = lambda status,body: replies.append((status,body))
        with patch.object(managed_satellite,"prepare_transport",side_effect=AssertionError("must not modify transport")):
            request.do_POST()
        self.assertEqual(replies[0][0],200)
        self.assertEqual(replies[0][1]["execution_eligibility"],"unchanged")
        self.assertFalse(replies[0][1]["transport_verified"])
        self.assertEqual(original, authority_snapshot())
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_preconnected_install(token, "gway-014", public, verified)

    def test_preconnected_rejects_missing_attested_enrollment(self):
        with self.assertRaises(EnrollmentRejected):
            self.ledger.register_catalog("gway-014", profile="remote-only", implementation="python", minutes=15,
                                         public_url="https://register.gelectriic.com")
        with self.ledger._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bootstrap_sessions").fetchone()[0], 0)

    def test_controlled_migration_requires_drain_preserves_history_and_is_idempotent(self):
        base = Path(self.temp.name)
        # Reconstruct an exact before-002 fixture using the public synthetic Ledger schema.
        issued = self.ledger.register("gway-014", public_url="https://register.gelectriic.com")
        with self.ledger._connect() as db:
            db.execute("DROP TABLE bootstrap_profiles")
            for col in ("selected_profile","implementation","install_enrollment_id","install_binding"):
                db.execute("ALTER TABLE bootstrap_sessions DROP COLUMN " + col)
            self.assertEqual(schema_state(db), "legacy")
        backups = base / "backups"
        backups.mkdir()
        with self.assertRaisesRegex(RuntimeError,"live bootstrap"):
            migrate(self.ledger.path, backups)
        self.ledger.revoke_bootstrap(issued["id"])
        before = self.ledger.bootstrap_status()
        self.assertEqual(migrate(self.ledger.path, backups), "migrated")
        self.assertEqual(self.ledger.bootstrap_status(), before)
        self.assertEqual(migrate(self.ledger.path, backups), "already_current")
        self.assertTrue(list(backups.glob("enrollment-pre-002-*.sqlite3")))

    def test_existing_local_preflight_reads_only(self):
        from gway_remote import wireguard_satellite as client
        public = base64.b64encode(bytes(range(32))).decode()
        def read(*args):
            if args == ("hostname", "-s"):
                return "gway-014"
            if args == ("wg", "show", "gway", "public-key"):
                return public
            raise AssertionError("unexpected network mutation")
        with patch.object(client.os,"geteuid",return_value=0), \
             patch.object(client.Path,"lstat",return_value=SimpleNamespace(st_mode=0o100600,st_uid=0)), \
             patch.object(client,"_run",side_effect=read):
            self.assertEqual(client.verify_existing_tunnel("gway-014",public),public)
            with self.assertRaises(PermissionError):
                client.verify_existing_tunnel("gway-014",base64.b64encode(bytes(range(1,33))).decode())
