import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote import bearer_renewal_probe_diagnostics as d
from gway_remote import probe_provision as p


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'probe-gway-001.json'
        self.state.write_text('{"state":"uncertain"}')
        self.state.chmod(0o600)
        self.good = {'configured': True, 'pending': False, 'refresh_ready': True, 'parent_valid': True}

    def test_reconcile_preserves_marker_and_writes_receipt(self):
        result, changed = d.reconcile(self.root, remote=lambda: self.good, execution=lambda: 'ok')
        self.assertTrue(changed)
        self.assertFalse(self.state.exists())
        archives = list(self.root.glob('probe-gway-001.reconciled-*.json'))
        self.assertEqual(len(archives), 1)
        self.assertEqual(json.loads(archives[0].read_text()), {'state': 'uncertain'})
        self.assertEqual(len(list(self.root.glob('probe-reconciliation-*.json'))), 1)

    def test_incomplete_evidence_never_clears_marker(self):
        for field, value in [('configured', False), ('pending', True), ('pending', None),
                             ('refresh_ready', False), ('parent_valid', False)]:
            with self.subTest(field=field, value=value):
                _, changed = d.reconcile(self.root, remote=lambda: {**self.good, field: value}, execution=lambda: 'ok')
                self.assertFalse(changed)
                self.assertTrue(self.state.exists())
        _, changed = d.reconcile(self.root, remote=lambda: self.good, execution=lambda: 'stale')
        self.assertFalse(changed)
        self.assertEqual(list(self.root.glob('*.reconciled-*.json')), [])

    def test_unavailable_remote_fails_closed(self):
        def failure(): raise OSError('secret')
        report, changed = d.reconcile(self.root, remote=failure, execution=lambda: 'ok')
        self.assertFalse(changed)
        self.assertIsNone(report['parent_valid'])
        self.assertNotIn('secret', str(report))

    def test_symlink_state_refused(self):
        self.state.unlink()
        self.state.symlink_to(self.root / 'other')
        with self.assertRaises(OSError):
            d.reconcile(self.root, remote=lambda: self.good, execution=lambda: 'ok')

    def test_malformed_marker_is_reported_and_preserved(self):
        for content in ('{private malformed content', '[]'):
            with self.subTest(content=content):
                self.state.write_text(content)
                report = d.evidence(self.root, remote=lambda: self.good, execution=lambda: 'ok')
                self.assertEqual(report['coordinator'], 'invalid')
                self.assertEqual(report['execution'], 'ok')
                self.assertTrue(report['configured'])
                self.assertNotIn(content, str(report))
                _, changed = d.reconcile(self.root, remote=lambda: self.good, execution=lambda: 'ok')
                self.assertFalse(changed)
                self.assertEqual(self.state.read_text(), content)
        self.assertEqual(list(self.root.glob('*.reconciled-*.json')), [])

    def test_diagnostic_does_not_disclose_parent(self):
        parent = 'a' * 24
        def invoke(account, action, payload):
            if action == 'renewal-status':
                return {'configured': True, 'pending': False, 'refresh_state': 'ready',
                        'parent_id': parent, 'parent_expires_at': 1000}
            return {'valid': True, 'parent_expires_at': 1000}
        report = p.diagnostic(invoke=invoke)
        self.assertEqual(report, self.good)
        self.assertNotIn(parent, str(report))

    def test_remote_status_requires_root_and_does_not_provision(self):
        with patch.object(p.os, 'geteuid', return_value=1000), patch.object(p, 'diagnostic') as inspect:
            self.assertEqual(p.main(['gway-001', '--status']), 1)
            inspect.assert_not_called()
        with patch.object(p.os, 'geteuid', return_value=0), patch.object(p, 'diagnostic', return_value=self.good), patch.object(p, 'provision') as provision:
            self.assertEqual(p.main(['gway-001', '--status']), 0)
            provision.assert_not_called()

    def test_execution_staleness_is_not_success(self):
        status = self.root / 'status.json'
        status.write_text(json.dumps({'sample_at': 100, 'execute': 'ok'}))
        info = os.stat(status)
        with patch.object(d.os, 'fstat', return_value=SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_size=info.st_size)):
            self.assertEqual(d.execution_status(status, now=lambda: 2000), 'stale')
            self.assertEqual(d.execution_status(status, now=lambda: 200), 'ok')

    def test_recorded_stage_and_time_are_bounded(self):
        self.state.write_text(json.dumps({'state': 'uncertain', 'stage': 'dispatch', 'started_at': 123}))
        report = d.evidence(self.root, remote=lambda: self.good, execution=lambda: 'ok')
        self.assertEqual((report['stage'], report['started_at']), ('dispatch', 123))


    def test_status_only_reports_known_failure_reasons(self):
        for reason, expected in [('timeout', 'timeout'), ('private text', None)]:
            with self.subTest(reason=reason):
                self.state.write_text(json.dumps({'state': 'uncertain', 'reason': reason}))
                report = d.evidence(self.root, remote=lambda: self.good, execution=lambda: 'ok')
                self.assertEqual(report['reason'], expected)
