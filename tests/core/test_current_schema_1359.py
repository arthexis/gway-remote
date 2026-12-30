"""The deployment preflight must reject a target lacking unique logical names."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from gway_remote import enrollment_id_migration as migration
from gway_remote.watchtower_enrollment_ledger import SCHEMA


class CurrentSchemaTests(unittest.TestCase):
    def test_missing_logical_name_uniqueness_blocks_preflight(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "incomplete.sqlite"
            ddl = SCHEMA.replace("device TEXT NOT NULL UNIQUE", "device TEXT NOT NULL", 1)
            self.assertNotEqual(ddl, SCHEMA)
            with closing(sqlite3.connect(path)) as db:
                db.executescript(ddl)
                unique = [tuple(row[2] for row in db.execute(f'PRAGMA index_info("{idx[1]}")'))
                          for idx in db.execute("PRAGMA index_list(devices)") if idx[2]]
                self.assertNotIn(("device",), unique)
            before = path.read_bytes()
            with self.assertRaises(RuntimeError):
                migration.main(["--ledger", str(path), "--check"])
            self.assertEqual(path.read_bytes(), before)
