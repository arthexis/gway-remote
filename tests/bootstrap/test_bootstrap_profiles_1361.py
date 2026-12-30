"""Draft catalog tests; only synthetic ledgers, never live enrollment."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from gway_remote.bootstrap_profiles import BootstrapProfileUnavailable, catalog_sql, select_profile
from gway_remote.bootstrap_script import render_bootstrap_script, REMOTE_ONLY_PROFILE
from gway_remote.watchtower_enrollment_ledger import Ledger


class BootstrapProfileCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = Ledger(Path(self.temp.name) / "synthetic.sqlite", network="10.99.0.0/24", gateway="10.99.0.1")

    def test_catalog_has_independent_dimensions_and_explicit_disabled_choices(self):
        with self.ledger._connect() as db:
            self.assertEqual(select_profile(db, "remote-wireguard", "python"), REMOTE_ONLY_PROFILE)
            for profile, implementation in (("remote-only", "python"), ("remote-only", "rust"),
                                            ("remote-wireguard", "rust"), ("ocpp-satellite", "python"),
                                            ("ocpp-satellite-collector", "python"), ("unknown", "python")):
                with self.subTest(profile=profile, implementation=implementation):
                    with self.assertRaises(BootstrapProfileUnavailable):
                        select_profile(db, profile, implementation)
            self.assertEqual(select_profile(db, "windows", "python"), "windows-user-v1")

    def test_catalog_rejection_changes_no_session_or_invitation(self):
        with self.assertRaises(BootstrapProfileUnavailable):
            self.ledger.register_catalog("gway-014", profile="remote-only", implementation="python",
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

    def test_disabled_legacy_issuance_and_rendering_fail_prior_to_side_effects(self):
        for profile in ("ocpp-satellite-v1", "ocpp-satellite-v5", "ocpp-satellite-collector-v2"):
            with self.subTest(profile=profile):
                with self.assertRaises(BootstrapProfileUnavailable):
                    self.ledger.register("gway-003", profile=profile, public_url="https://register.gelectriic.com")
                with self.assertRaises(BootstrapProfileUnavailable):
                    render_bootstrap_script("synthetic", "gway-003", "synthetic", profile=profile)
        with self.assertRaises(BootstrapProfileUnavailable):
            self.ledger.register_collector_continuation("gway-003", minutes=15, public_url="https://register.gelectriic.com")
        with self.ledger._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bootstrap_sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM invitations").fetchone()[0], 0)

    def test_migration_retains_old_recipe_rows(self):
        # The real existing-ledger migration is an explicitly controlled future maintenance step.
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE bootstrap_sessions(id TEXT PRIMARY KEY,profile TEXT)")
        db.execute("INSERT INTO bootstrap_sessions VALUES('old','remote-only-v1')")
        db.commit()
        db.executescript(catalog_sql())
        self.assertEqual(db.execute("SELECT * FROM bootstrap_sessions").fetchone(), ('old','remote-only-v1',None,None))
        self.assertEqual(db.execute("SELECT enabled FROM bootstrap_profiles WHERE profile='remote-only-v1'").fetchone()[0], 0)
        db.close()

    def test_unsupported_renderer_dimensions_fail_closed(self):
        for options in ({"implementation":"rust"},{"connectivity":"existing-wireguard"}):
            with self.assertRaises(BootstrapProfileUnavailable):
                render_bootstrap_script("synthetic", "gway-014", "synthetic", **options)
