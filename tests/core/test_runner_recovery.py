import contextlib
import datetime as dt
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from gway_remote import runner_recovery as watch

NOW = dt.datetime(2026, 12, 6, 17, 30, tzinfo=dt.timezone.utc)
LABELS = ['self-hosted', 'Linux', 'ARM64', 'gway-001']


class API:
    def __init__(self, status='online', busy=False, labels=LABELS):
        self.status, self.busy, self.labels = status, busy, labels
        self.assigned = False

    def get(self, path):
        if '/actions/runners?' in path:
            return {'runners': [{'name': 'gway-001', 'status': self.status, 'busy': self.busy,
                                 'labels': [{'name': label} for label in LABELS]}]}
        if '/jobs?' in path:
            return {'jobs': [{'id': 456, 'status': 'in_progress' if self.assigned else 'queued',
                              'runner_id': 0, 'labels': self.labels,
                              'created_at': '2026-12-06T17:25:00Z'}]}
        if '/actions/jobs/456' in path:
            return {'status': 'in_progress' if self.assigned else 'queued', 'runner_name': watch.RUNNER}
        if 'status=queued' in path:
            return {'workflow_runs': [{'id': 123, 'status': 'queued'}]}
        return {'workflow_runs': []}


class RunnerWatchdogTests(unittest.TestCase):
    def test_exact_labels_and_runner_state(self):
        self.assertEqual(watch.evidence(API())[0], 'idle')
        self.assertEqual(watch.evidence(API(labels=LABELS + ['extra'])), ('idle', {}))
        self.assertEqual(watch.evidence(API(busy=True)), ('busy', {}))
        self.assertEqual(watch.evidence(API(status='offline')), ('offline', {}))

    def test_truncated_pagination_fails_closed(self):
        class Full:
            def get(self, path):
                return {'runners': [{}] * 100}
        with self.assertRaises(ValueError):
            watch.pages(Full(), '/runners', 'runners')

    @patch.object(watch, 'local_evidence', return_value=True)
    @patch.object(watch, 'log_listener_evidence')
    @patch.object(watch, 'notify', return_value=0)
    def test_warn_once_after_five_minutes_and_two_samples_then_resolve(self, notify, journal, local):
        api = API()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as log:
            state = Path(directory) / 'state.json'
            watch.cycle(api, NOW - dt.timedelta(seconds=60), state)
            notify.assert_not_called()
            watch.cycle(api, NOW, state)
            watch.cycle(api, NOW + dt.timedelta(seconds=60), state)
            journal.assert_called_once()
            notify.assert_called_once()
            self.assertIn('--id=runner-stall-456', notify.call_args.args[0])
            api.assigned = True
            watch.cycle(api, NOW + dt.timedelta(seconds=120), state)
            self.assertIn('runner_stall_resolved job=456 reason=assigned', log.getvalue())
            self.assertEqual(state.read_text(), '{}')

    @patch.object(watch, 'local_evidence', return_value=True)
    @patch.object(watch, 'log_listener_evidence')
    @patch.object(watch, 'notify', side_effect=[1, 0])
    def test_notification_retry_is_immutable(self, notify, journal, local):
        api = API()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            state = Path(directory) / 'state.json'
            watch.cycle(api, NOW - dt.timedelta(seconds=60), state)
            self.assertEqual(watch.cycle(api, NOW, state), 1)
            self.assertEqual(watch.cycle(api, NOW + dt.timedelta(seconds=60), state), 0)
            self.assertEqual(notify.call_args_list[0], notify.call_args_list[1])

    @patch.object(watch, 'local_evidence', return_value=True)
    @patch.object(watch, 'notify')
    def test_busy_sample_breaks_stall_confirmation(self, notify, local):
        api = API()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            state = Path(directory) / 'state.json'
            watch.cycle(api, NOW, state)
            api.busy = True
            watch.cycle(api, NOW + dt.timedelta(seconds=60), state)
            api.busy = False
            watch.cycle(api, NOW + dt.timedelta(seconds=120), state)
            notify.assert_not_called()

    @patch.object(watch, 'GitHubReadOnly')
    def test_preflight_reports_permission_denial_without_raw_error(self, api):
        api.return_value.get.side_effect = HTTPError('https://example.com', 403, 'raw message', {}, None)
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(watch.main(['--preflight']), 1)
            self.assertEqual(log.getvalue(), 'runner_watch_unavailable github_http=403\n')

    def test_units_can_only_alert(self):
        root = Path(__file__).resolve().parents[2]
        unit = (root / 'deploy/systemd/gway-runner-watchdog.service').read_text()
        self.assertIn('NoNewPrivileges=true', unit)
        self.assertIn('ExecStart=/usr/bin/python3 -m gway_remote.runner_recovery\n', unit)
        self.assertNotIn('sudo', unit)
        self.assertNotIn('--apply', unit)
