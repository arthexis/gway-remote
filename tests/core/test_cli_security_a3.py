"""A3 frozen argparse contracts and mocked security rejection paths."""
import argparse
import getpass
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gway_remote.cli import security
from gway_remote.cli.security import dispatch

GOLDEN = json.loads(Path(__file__).with_name('cli_security_a3_golden.json').read_text())


class CliSecurityA3Tests(unittest.TestCase):
    def test_pre_refactor_cli_contracts(self):
        for arguments, expected in GOLDEN.items():
            with self.subTest(arguments=arguments):
                proc = subprocess.run([sys.executable, '-m', 'gway_remote', *arguments.split()],
                                      capture_output=True, check=False)
                self.assertEqual(proc.returncode, expected['code'])
                if arguments == "register --help":
                    for option in (b"renew", b"reset", b"--confirm-reset", b"--dry-run", b"--json", b"--all"):
                        self.assertIn(option, proc.stdout)
                elif arguments == "bearer --help":
                    for option in (b"issue", b"revoke", b"issue-health-probe",
                                   b"install-observer", b"bind-requests"):
                        self.assertIn(option, proc.stdout)
                elif arguments == "bearer issue --help":
                    for option in (b"--days", b"--scope", b"--adopt-existing-root", b"gway:read", b"gway:execute",
                                   b"Legacy or dedicated credential compatibility only"):
                        self.assertIn(option, proc.stdout)
                else:
                    self.assertEqual(hashlib.sha256(proc.stdout).hexdigest(), expected['stdout_sha256'])
                if arguments == "register":
                    self.assertIn(b"the following arguments are required: target", proc.stderr)
                else:
                    # Python 3.12 argparse omits quotes around the list of valid choices.
                    key = "stderr_sha256_312" if sys.version_info[:2] == (3, 12) and "stderr_sha256_312" in expected else "stderr_sha256"
                    self.assertEqual(hashlib.sha256(proc.stderr).hexdigest(), expected[key])

    def test_unrelated_command_not_dispatched(self):
        self.assertFalse(dispatch(SimpleNamespace(command='status'), None))

    def test_exec_denial_does_not_leak_details(self):
        args = SimpleNamespace(command='exec', exec_action='grant', node='gway-001')
        with patch('gway_remote.watchtower_exec_eligibility.run_action',
                   side_effect=PermissionError('private information')):
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
                dispatch(args, argparse.ArgumentParser())
            self.assertEqual(raised.exception.code, 1)
            self.assertEqual(error.getvalue(),
                             'gway-remote: execution eligibility unavailable: PermissionError\\n')

    def test_bearer_issue_requires_tty_before_registry(self):
        args = SimpleNamespace(command='bearer', bearer_action='issue')
        with patch('sys.stdin.isatty', return_value=False), \
             patch('gway_remote.mcp_bearer_cli.assume_auth_identity') as auth:
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
                dispatch(args, argparse.ArgumentParser())
            self.assertEqual(raised.exception.code, 1)
            auth.assert_not_called()
            self.assertIn('requires an interactive console', error.getvalue())

    def observer_console(self, stack):
        stack.enter_context(patch.object(security.os, 'geteuid', return_value=0))
        for stream in ('stdin', 'stdout', 'stderr'):
            stack.enter_context(patch('sys.' + stream + '.isatty', return_value=True))
        stack.enter_context(patch.object(security, '_OBSERVER_INSTALLER', new_callable=MagicMock))
        security._OBSERVER_INSTALLER.lstat.return_value = SimpleNamespace(
            st_mode=0o100755, st_uid=0)
        security._OBSERVER_INSTALLER.__str__.return_value = '/usr/local/libexec/gway-mcp-external-health'

    def test_observer_install_passes_bearer_only_over_stdin(self):
        bearer = 'gwr_' + '0' * 24 + '_' + 'a' * 43
        args = SimpleNamespace(command='bearer', bearer_action='install-observer', days=29)
        out = StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(out))
            self.observer_console(stack)
            prompt = stack.enter_context(patch.object(security.getpass, 'getpass', return_value=bearer))
            child = stack.enter_context(patch.object(security.subprocess, 'run', return_value=SimpleNamespace(returncode=0)))
            stack.enter_context(patch.object(security.time, 'time', return_value=1000))
            self.assertTrue(dispatch(args, argparse.ArgumentParser()))
        prompt.assert_called_once()
        self.assertEqual(child.call_args.args[0],
                         ['/usr/local/libexec/gway-mcp-external-health', '--install-read-bearer'])
        details = child.call_args.kwargs
        self.assertEqual(json.loads(details['input']),
                         {'bearer': bearer, 'expires_at': 1000 + 29 * 86400})
        self.assertEqual(details['stdout'], subprocess.DEVNULL)
        self.assertEqual(details['stderr'], subprocess.DEVNULL)
        self.assertEqual(out.getvalue(), 'Read-only observer bearer installed.\n')

    def test_observer_install_is_console_only_and_never_echoes(self):
        args = SimpleNamespace(command='bearer', bearer_action='install-observer', days=29)
        with redirect_stderr(StringIO()), patch('sys.stdin.isatty', return_value=False), \
             patch.object(security.getpass, 'getpass') as prompt:
            with self.assertRaises(SystemExit):
                dispatch(args, argparse.ArgumentParser())
            prompt.assert_not_called()
        with ExitStack() as stack:
            stack.enter_context(redirect_stderr(StringIO()))
            self.observer_console(stack)
            stack.enter_context(patch.object(security.getpass, 'getpass', side_effect=getpass.GetPassWarning))
            child = stack.enter_context(patch.object(security.subprocess, 'run'))
            with self.assertRaises(SystemExit):
                dispatch(args, argparse.ArgumentParser())
            child.assert_not_called()

    def test_probe_issue_requires_tty_before_registry(self):
        args=SimpleNamespace(command='bearer',bearer_action='issue-health-probe')
        with patch('sys.stdin.isatty',return_value=False),patch('gway_remote.mcp_bearer_cli.assume_auth_identity') as auth:
            with redirect_stderr(StringIO()),self.assertRaises(SystemExit):
                dispatch(args,argparse.ArgumentParser())
            auth.assert_not_called()

    def test_watchtower_nonroot_denied_before_ledger(self):
        args = SimpleNamespace(command='watchtower', read_only_stage=False, action='status')
        with patch('os.geteuid', return_value=1000), \
             patch('gway_remote.watchtower_enrollment.Ledger') as ledger:
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
                dispatch(args, argparse.ArgumentParser())
            self.assertEqual(raised.exception.code, 1)
            ledger.assert_not_called()
            self.assertIn('requires root or sudo', error.getvalue())

    def test_host_pin_denied_without_inventory_approval(self):
        args = SimpleNamespace(command='inspection-host-pin', node='gway-001')
        proc = SimpleNamespace(stdout='{"remote_inspection_allowed": false}')
        with patch('subprocess.run', return_value=proc), \
             patch('gway_remote.host_trust.pin_from_watchtower') as pin:
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as raised:
                dispatch(args, argparse.ArgumentParser())
            self.assertEqual(raised.exception.code, 1)
            pin.assert_not_called()
            self.assertIn('host pin denied: ValueError', error.getvalue())
