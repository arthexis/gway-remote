import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    'health_retention_preview', Path(__file__).resolve().parents[1] /
    'scripts/health-retention-preview.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class StoragePreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / '.cache/pip'
        self.root.mkdir(parents=True)

    def test_quota_advisory_and_no_deletion(self):
        data = self.root / 'data'
        data.write_bytes(b'x' * 2 * 1048576)
        r = m.preview(self.home, os.getuid(), {**m.QUOTAS, 'pip': 1})
        self.assertTrue(r['dry_run'])
        self.assertFalse(r['deletion_enabled'])
        self.assertGreaterEqual(r['entries'][0]['excess_bytes'], 1048576)
        self.assertFalse(r['entries'][0]['deletable'])
        self.assertTrue(data.exists())

    def test_symlink_and_repository_block(self):
        (self.root / 'link').symlink_to(self.home)
        self.assertEqual(m.inventory(self.root, os.getuid())['status'], 'blocked')
        other = self.home / 'other'
        other.mkdir()
        (other / '.git').mkdir()
        self.assertEqual(m.inventory(other, os.getuid())['status'], 'blocked')

    def test_wrong_owner_budget_and_invalid_quota(self):
        (self.root / 'data').touch()
        self.assertEqual(m.inventory(self.root, os.getuid()+1)['status'], 'blocked')
        self.assertEqual(m.inventory(self.root, os.getuid(), limit=0)['status'], 'blocked')
        with self.assertRaises(ValueError):
            m.preview(self.home, os.getuid(), {**m.QUOTAS, 'pip': True})
