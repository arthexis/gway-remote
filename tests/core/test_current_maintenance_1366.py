"""A current database still requires a drained service before forced refresh."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from gway_remote.enrollment_maintenance_preflight import disposition, migrate_release, ready
from tests.support.ledger_migration_1359 import legacy_fixture


class CurrentMaintenance(unittest.TestCase):
    def test_current_owner_must_drain_before_stop(self):
        for policy in (False, True):
            for blocker in ("session", "operation", "reset"):
                with self.subTest(policy=policy, blocker=blocker), TemporaryDirectory() as tmp:
                    path = Path(tmp) / "synthetic.db"
                    with closing(sqlite3.connect(path)) as db:
                        legacy_fixture(db, policy=policy)
                        migrate_release(path, Path(tmp))
                        if blocker == "session":
                            db.execute("INSERT INTO invitations(id,device,token_hash,expires_at) "
                                       "VALUES ('i','gway-901','synthetic','2099-01-01T00:00:00+00:00')")
                            db.execute("INSERT INTO bootstrap_sessions(id,session_hash,invitation_id,device,expires_at) "
                                       "VALUES ('s','synthetic','i','gway-901','2099-01-01T00:00:00+00:00')")
                        elif blocker == "operation":
                            db.execute("UPDATE operations SET state='reserved' WHERE id='2'")
                        else:
                            db.execute("UPDATE provisioning_resets SET state='pending',completed_at=NULL")
                        db.commit()
                        self.assertEqual(disposition(db), "current")
                        with self.assertRaisesRegex(RuntimeError, "live bootstrap|pending enrollment"):
                            ready(db, "2026-01-01T00:00:00+00:00")
