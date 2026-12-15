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

from gway_remote.bootstrap_collector import authorized_config, signed_message, verify_host_proof, parse_config, ensure_staged_config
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

    def sign(self, secret, *, device=DEVICE, public_key=KEY, completion=False):
        return subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", "gway-collector-bootstrap-v1"],
            input=signed_message(secret, device, public_key, completion=completion), check=True, capture_output=True,
        ).stdout.decode("ascii")

    @patch("gway_remote.bootstrap_collector.stage_config")
    @patch("gway_remote.bootstrap_collector.subprocess.run")
    @patch("gway_remote.bootstrap_collector.load_staged_config")
    def test_lookup_only_for_missing_staged_config(self, load, run, stage):
        ensure_staged_config(self.ledger, DEVICE)
        run.assert_not_called()
        load.side_effect = FileNotFoundError
        raw = (f'[forwarder]\nsource_id = "{DEVICE}"\nendpoint = "{FAKE_CONFIG["endpoint"]}"\n'
               f'token = "{FAKE_CONFIG["token"]}"\n').encode("ascii")
        run.return_value = subprocess.CompletedProcess([], 0, (FAKE_CONFIG["token"] + "\n").encode("ascii"))
        ensure_staged_config(self.ledger, DEVICE)
        self.assertEqual(run.call_args.args[0][-3:], ["gway-collector-enrollment", "enrollment-token", DEVICE])
        stage.assert_called_once_with(self.ledger, DEVICE, raw)

    @patch("gway_remote.bootstrap_collector.stage_config")
    @patch("gway_remote.bootstrap_collector.subprocess.run")
    @patch("gway_remote.bootstrap_collector.load_staged_config", side_effect=FileNotFoundError)
    def test_lookup_failure_does_not_stage_response(self, load, run, stage):
        for status in (0, 1):
            with self.subTest(status=status):
                run.return_value = subprocess.CompletedProcess([], status, b"private response")
                with self.assertRaisesRegex(RuntimeError, "^Collector credential lookup unavailable$"):
                    ensure_staged_config(self.ledger, DEVICE)
        stage.assert_not_called()

    def test_fresh_delivery_requires_committed_attested_peer_and_real_signature(self):
        secret = self.enroll()
        with patch("gway_remote.bootstrap_collector.load_staged_config", return_value=FAKE_CONFIG) as load:
            with self.assertRaises(EnrollmentRejected):
                authorized_config(self.ledger, secret, DEVICE, KEY, "invalid")
            load.assert_not_called()
            self.assertEqual(authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret)), FAKE_CONFIG)
            self.assertEqual(authorized_config(self.ledger, secret, DEVICE, KEY, self.sign(secret)), FAKE_CONFIG)
            with self.assertRaises(EnrollmentRejected):
                self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE_V2)
            with self.assertRaises(EnrollmentRejected):
                verify_host_proof(self.ledger, secret, DEVICE, KEY, self.sign(secret), completion=True)
            host = verify_host_proof(self.ledger, secret, DEVICE, KEY, self.sign(secret, completion=True), completion=True)
            self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=SATELLITE_PROFILE_V2, managed_host_key=host))
            with sqlite3.connect(self.ledger.path) as db:
                self.assertEqual(db.execute("SELECT enabled,host_public_key FROM execution_eligibility WHERE device=?", (DEVICE,)).fetchone(), (1, self.public))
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
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=COLLECTOR_CONTINUATION, managed_host_key=self.public))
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
        self.assertNotIn("/complete", full)
        self.assertIn("client.py\" collector", resume)
        self.assertNotIn("client.py\" bootstrap", resume)
        self.assertNotIn("apt-get install", resume)
        self.assertNotIn("provision-satellite.sh", resume)
        self.assertNotIn("/complete", resume)

    def test_v3_profile_preserves_issued_recipes_and_uses_corrected_pins(self):
        from gway_remote.bootstrap_script import (
            SATELLITE_PROFILE_V3, SATELLITE_REMOTE_V3, SATELLITE_REPORTS_V3,
            SATELLITE_REMOTE_V2, SATELLITE_REPORTS, COLLECTOR_CONTINUATION_V2,
        )
        v2 = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=SATELLITE_PROFILE_V2).decode()
        v3 = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=SATELLITE_PROFILE_V3).decode()
        resume = render_bootstrap_script("a" * 43, DEVICE, KEY, profile=COLLECTOR_CONTINUATION_V2).decode()
        for script in (v2, v3, resume):
            subprocess.run(["sh", "-n"], input=script, text=True, check=True)
        self.assertIn(SATELLITE_REMOTE_V2, v2)
        self.assertIn(SATELLITE_REPORTS, v2)
        self.assertNotIn(SATELLITE_REMOTE_V3, v2)
        self.assertIn(SATELLITE_REMOTE_V3, v3)
        self.assertIn(SATELLITE_REPORTS_V3, v3)
        self.assertNotIn(SATELLITE_REPORTS, v3)
        self.assertIn("--profile ocpp-satellite-v3", v3)
        self.assertIn(SATELLITE_REMOTE_V3, resume)
        self.assertNotIn("client.py\" bootstrap", resume)
        self.assertNotIn("provision-satellite.sh", resume)
        self.assertNotIn("apt-get install", resume)
        secret = self.enroll(SATELLITE_PROFILE_V3)
        self.assertEqual(self.ledger.bootstrap_session(secret)["profile"], SATELLITE_PROFILE_V3)
        new = self.bearer(self.ledger.register_collector_continuation(
            DEVICE, minutes=15, public_url=ORIGIN, profile=COLLECTOR_CONTINUATION_V2))
        self.assertEqual(self.ledger.bootstrap_session(new)["profile"], COLLECTOR_CONTINUATION_V2)
        with self.assertRaises(EnrollmentRejected):
            self.ledger.reserve(device=DEVICE, public_key=KEY, token=new, occupied=[])
        with self.assertRaises(EnrollmentRejected):
            self.ledger.bootstrap_session(secret)
        host = verify_host_proof(self.ledger, new, DEVICE, KEY, self.sign(new, completion=True), completion=True)
        self.assertTrue(self.ledger.complete_bootstrap(new, DEVICE, KEY, profile=COLLECTOR_CONTINUATION_V2, managed_host_key=host))

    def test_revocation_hold_cannot_be_cleared_by_continuation(self):
        self.enroll(SATELLITE_PROFILE)
        from gway_remote.watchtower_exec_eligibility import set_eligibility
        with patch("gway_remote.watchtower_exec_eligibility.os.geteuid", return_value=0):
            set_eligibility(DEVICE, False, ledger=self.ledger.path)
        secret = self.bearer(self.ledger.register_collector_continuation(DEVICE, minutes=15, public_url=ORIGIN))
        with self.assertRaises(EnrollmentRejected):
            self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=COLLECTOR_CONTINUATION, managed_host_key=self.public)
        with sqlite3.connect(self.ledger.path) as db:
            self.assertEqual(db.execute("SELECT enabled FROM execution_eligibility WHERE device=?", (DEVICE,)).fetchone(), (0,))

    def test_future_006_is_explicit_and_credential_bound(self):
        device = "gway-006"
        secret = self.bearer(self.ledger.register(device, public_url=ORIGIN, profile=SATELLITE_PROFILE_V2))
        enrollment = self.ledger.reserve(device=device, public_key=KEY, token=secret,
                                         occupied=[], ssh_host_key=self.public)
        self.ledger.advance(enrollment.operation_id, "committed")
        proof = self.sign(secret, device=device, completion=True)
        host = verify_host_proof(self.ledger, secret, device, KEY, proof, completion=True)
        self.assertTrue(self.ledger.complete_bootstrap(secret, device, KEY, profile=SATELLITE_PROFILE_V2, managed_host_key=host))
        script = render_bootstrap_script("a" * 43, device, KEY, profile=SATELLITE_PROFILE_V2).decode()
        self.assertIn("= gway-006", script)
        subprocess.run(["sh", "-n"], input=script, text=True, check=True)
        raw = ('[forwarder]\nsource_id = "gway-006"\nendpoint = "https://collector.gelectriic.com/api/replication"\ntoken = "' + "a" * 48 + '"\n').encode()
        self.assertEqual(parse_config(raw, device)["source_id"], device)
        with self.assertRaises(ValueError):
            parse_config(raw, DEVICE)
        with self.assertRaises(ValueError):
            self.ledger.register("gway-004", public_url=ORIGIN, profile=SATELLITE_PROFILE_V2)

    def test_transport_is_pinned_before_admission_and_preserves_other_entries(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gway_remote import managed_satellite as managed

        self.enroll(SATELLITE_PROFILE)
        secret = self.bearer(self.ledger.register_collector_continuation(DEVICE, minutes=15, public_url=ORIGIN))
        cfg_dir = self.path / "etc"
        cfg_dir.mkdir(mode=0o700)
        config = cfg_dir / "execute.json"
        ssh_dir = self.path / "ssh"
        ssh_dir.mkdir(mode=0o700)
        identity = ssh_dir / "relay_identity"
        known = ssh_dir / "known_hosts"
        identity.write_text("fixture private identity")
        known.write_text("existing pinned host\n")
        for item in (identity, known):
            item.chmod(0o600)
        source = {"node": "gway-001", "address": "10.90.0.2",
                  "ssh_host_alias": "gway-001", "known_hosts": str(known),
                  "identity_file": str(identity), "host_key_sha256": "0" * 64,
                  "remote_user": "gway-relay"}
        original = json.dumps({"enabled": True, "nodes": [source]}).encode()
        config.write_bytes(original)
        config.chmod(0o640)
        lstat = Path.lstat
        fstat = os.fstat

        def root_info(info):
            return SimpleNamespace(st_uid=0, st_gid=info.st_gid, st_mode=info.st_mode,
                                   st_nlink=info.st_nlink, st_size=info.st_size)

        def fixture_lstat(path):
            info = lstat(path)
            return root_info(info) if path in (cfg_dir, config) else info

        def write(path, raw, info, *, create=False):
            with path.open("xb" if create else "wb") as stream:
                stream.write(raw)
            path.chmod(info.st_mode & 0o777)

        probe = Mock(side_effect=OSError("fixture relay unreachable"))
        with patch.object(managed.os, "geteuid", return_value=0), \
             patch.object(Path, "lstat", fixture_lstat), \
             patch.object(managed.os, "fstat", side_effect=lambda fd: root_info(fstat(fd))), \
             patch.object(managed, "_atomic_write", side_effect=write), \
             patch.object(managed, "export_public_key"):
            with self.assertRaises(OSError):
                managed.prepare_transport(self.ledger, secret, DEVICE, KEY, self.public,
                                          config=config, probe=probe)
            self.assertEqual(config.read_bytes(), original)
            probe.side_effect = None
            entry = managed.prepare_transport(self.ledger, secret, DEVICE, KEY, self.public,
                                              config=config, probe=probe)
            self.assertEqual(json.loads(config.read_text())["nodes"], [source, entry])
            self.assertEqual(entry["node"], DEVICE)
            self.assertEqual(Path(entry["known_hosts"]).read_text(), DEVICE + " " + self.public + "\n")
            self.assertEqual(known.read_text(), "existing pinned host\n")
            self.assertEqual(identity.read_text(), "fixture private identity")
            with sqlite3.connect(self.ledger.path) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='execution_eligibility'").fetchone())
            second = managed.prepare_transport(self.ledger, secret, DEVICE, KEY, self.public,
                                               config=config, probe=probe)
            self.assertEqual(entry, second)
            self.assertEqual(json.loads(config.read_text())["nodes"], [source, entry])
        self.assertTrue(self.ledger.complete_bootstrap(secret, DEVICE, KEY, profile=COLLECTOR_CONTINUATION,
                                                       managed_host_key=self.public))
