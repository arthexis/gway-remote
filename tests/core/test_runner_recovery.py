import datetime as dt
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import runner_recovery as recovery

NOW = dt.datetime(2026, 12, 6, 17, 30, tzinfo=dt.timezone.utc)
LABELS = ['self-hosted', 'Linux', 'ARM64', 'gway-001']


class API:
    def __init__(self, busy=False, labels=LABELS, job_status='queued'):
        self.busy = busy
        self.labels = labels
        self.job_status = job_status

    def get(self, path):
        if '/actions/runners?' in path:
            return {'runners': [{'name': 'gway-001', 'status': 'online', 'busy': self.busy,
                                 'labels': [{'name': label} for label in LABELS]}]}
        if '/jobs?' in path:
            return {'jobs': [{'id': 456, 'status': self.job_status, 'runner_id': 0,
                              'labels': self.labels, 'created_at': '2026-12-06T17:08:27Z'}]}
        if 'status=queued' in path:
            return {'workflow_runs': [{'id': 123, 'status': 'queued'}]}
        return {'workflow_runs': []}


class RunnerRecoveryTests(unittest.TestCase):
    def test_qualifies_only_old_matching_unassigned_jobs(self):
        self.assertEqual(recovery.evidence(API(), NOW, 600), {456})
        self.assertEqual(recovery.evidence(API(labels=LABELS + ['extra']), NOW, 600), set())
        self.assertEqual(recovery.evidence(API(job_status='in_progress'), NOW, 600), set())
        self.assertEqual(recovery.evidence(API(), NOW, 2000), set())
        self.assertIsNone(recovery.evidence(API(busy=True), NOW, 600))

    def test_truncated_pagination_fails_closed(self):
        class Full:
            def get(self, path):
                return {'runners': [{}] * 100}
        with self.assertRaises(ValueError):
            recovery.pages(Full(), '/runners', 'runners')

    @patch('gway_remote.runner_recovery.time.sleep')
    @patch('gway_remote.runner_recovery.local_idle', return_value=True)
    @patch('gway_remote.runner_recovery.GitHubReadOnly')
    @patch('gway_remote.runner_recovery.evidence')
    @patch('gway_remote.runner_recovery.subprocess.run')
    def test_restart_requires_repeated_same_evidence_and_has_cooldown(self, run, evidence, api, idle, sleep):
        evidence.return_value = {456}
        api.return_value.get.return_value = {'runner_name': 'gway-001', 'status': 'in_progress'}
        run.return_value.returncode = 0
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(recovery.main(['--apply', '--state-dir', directory]), 0)
            self.assertEqual(recovery.main(['--apply', '--state-dir', directory]), 1)
        restarts = [c for c in run.call_args_list if 'restart' in c.args[0]]
        self.assertEqual(len(restarts), 1)
        self.assertEqual(restarts[0].args[0][-1], recovery.UNIT)

    @patch('gway_remote.runner_recovery.time.sleep')
    @patch('gway_remote.runner_recovery.local_idle', return_value=True)
    @patch('gway_remote.runner_recovery.GitHubReadOnly')
    @patch('gway_remote.runner_recovery.evidence', side_effect=[{456}, {457}])
    @patch('gway_remote.runner_recovery.subprocess.run')
    def test_changed_job_prevents_restart(self, run, evidence, api, idle, sleep):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(recovery.main(['--apply', '--state-dir', directory]), 1)
        run.assert_not_called()

    @patch('gway_remote.runner_recovery.local_idle', return_value=True)
    @patch('gway_remote.runner_recovery.GitHubReadOnly')
    @patch('gway_remote.runner_recovery.evidence', return_value={456})
    @patch('gway_remote.runner_recovery.subprocess.run')
    def test_default_is_read_only(self, run, evidence, api, idle):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(recovery.main(['--state-dir', directory]), 0)
        run.assert_not_called()
