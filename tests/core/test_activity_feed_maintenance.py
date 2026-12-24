from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from gway_remote.activity_feed import ActivityFeedStore
from gway_remote.activity_feed_maintenance import status, copy_database, prune
from gway_remote.activity_feed_quota import configure
from gway_remote.activity_feed_http import validate_grants
from tests.core.test_activity_feed import event

class MaintenanceTests(unittest.TestCase):
    def test_backup_restore_new_and_retention(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "feed.sqlite"
            now = datetime.now(timezone.utc) - timedelta(days=181)
            store = ActivityFeedStore(path, clock=lambda: now)
            path.chmod(0o600)
            record, _ = store.append(event(), producer="test", allowed_source="/gway/deploy")
            self.assertEqual(status(path)["events"], 1)
            backup = root / "backup.sqlite"
            restored = root / "restored.sqlite"
            copy_database(path, backup)
            copy_database(backup, restored)
            self.assertEqual(ActivityFeedStore(restored).get(record["seq"]), record)
            with self.assertRaises(FileExistsError):
                copy_database(path, restored)
            self.assertEqual(prune(path)["removed"], 1)
            self.assertEqual(status(path)["events"], 0)
            self.assertEqual(status(restored)["events"], 1)

    def test_page_budget_and_policy(self):
        with sqlite3.connect(":memory:") as db:
            configure(db, 65536, 8192)
            self.assertLessEqual(db.execute("PRAGMA max_page_count").fetchone()[0] *
                                 db.execute("PRAGMA page_size").fetchone()[0], 65536)
        grant = {"enabled":True,"source":"/test","nodes":[None],"repositories":[None],"types":["backup.verified"]}
        self.assertEqual(len(validate_grants({"a"*24:grant})),1)
        for bad in (["*"],[None],["backup.verified","backup.verified"]):
            with self.assertRaises(ValueError):
                validate_grants({"a"*24:{**grant,"types":bad}})

    def test_private_initialization_and_queue_observability(self):
        from gway_remote.activity_feed_maintenance import main
        from gway_remote.activity_feed_outbox import Outbox
        from contextlib import redirect_stdout
        from io import StringIO
        import json
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "private.sqlite"
            for created in (True,False):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["--database",str(path),"init"]),0)
                self.assertEqual(json.loads(output.getvalue())["created"],created)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            box = Outbox(root/"queue",clock=lambda:1000)
            box.enqueue(event())
            metrics = box.metrics()
            self.assertEqual(metrics["pending"],1)
            self.assertEqual(metrics["oldest_pending_age_seconds"],0)
            self.assertGreater(metrics["total_file_bytes"],0)

    def test_ordinary_directory_is_not_a_physical_quota(self):
        from gway_remote.activity_feed_maintenance import check_volume
        with TemporaryDirectory() as tmp:
            with self.assertRaises(PermissionError):
                check_volume(Path(tmp),"central")

    def test_audit_grants_reports_exact_node_without_principal_ids(self):
        from gway_remote.activity_feed_maintenance import audit_grants
        import json
        grant = {"enabled":True,"source":"/nodes/gway-001","nodes":["gway-001"],
                 "repositories":["arthexis/gway-remote"],"types":["github.ci_opened"]}
        grants = {"a"*24:grant, "b"*24:{**grant,"enabled":False},
                  "c"*24:{**grant,"source":"/nodes/gway-002","nodes":["gway-002"]}}
        self.assertEqual(audit_grants(grants),{"valid":True,"grants":3,"enabled":2})
        result = audit_grants(grants,node="gway-001")
        self.assertEqual(len(result["matching_policies"]),2)
        self.assertFalse(result["unambiguous"])
        self.assertFalse(result["credential_validity_checked"])
        self.assertNotIn("a"*24,json.dumps(result))
        self.assertNotIn("b"*24,json.dumps(result))
        result = audit_grants(grants,node="gway-001",principal="a"*24)
        self.assertTrue(result["unambiguous"])
        self.assertEqual(result["matching_policies"],[grant])
        self.assertFalse(audit_grants(grants,node="gway-001",principal="c"*24)["matching_policies"])
        self.assertEqual(audit_grants(grants,node="gway-005")["matching_policies"],[])
        with self.assertRaises(ValueError):
            audit_grants(grants,node="*")
        with self.assertRaises(ValueError):
            audit_grants(grants,node="gway-001",principal="*")
        with self.assertRaises(ValueError):
            audit_grants(grants,principal="a"*24)

    def test_audit_cli_uses_existing_local_registry_only(self):
        from gway_remote.activity_feed_maintenance import main
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        import json
        grant = {"enabled":True,"source":"/nodes/gway-001","nodes":["gway-001"],
                 "repositories":[None],"types":["backup.verified"]}
        with patch("gway_remote.activity_feed_http.load_feed_grants",return_value={"a"*24:grant}) as load:
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["audit-grants","--node","gway-001","--principal","a"*24]),0)
            self.assertEqual(json.loads(output.getvalue())["matching_policies"],[grant])
            self.assertNotIn("a"*24,output.getvalue())
            load.assert_called_once()
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["status","--node","gway-001"]),1)
            load.assert_called_once()
