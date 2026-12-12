import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from gway_remote import bearer_renewal_feed as f

class FeedCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.entry = {'node':'gway-001','repositories':['arthexis/gway-remote'],
                      'notifications':False,'days':30,'lead_days':5}
    def test_not_due_and_successful_run_can_recur(self):
        calls=[]
        def run(entry): calls.append(entry); return 'not_due'
        self.assertEqual(f.run(self.entry,self.root,runner=run,bastion=lambda:True),'not_due')
        self.assertEqual(f.run(self.entry,self.root,runner=run,bastion=lambda:True),'not_due')
        self.assertEqual(len(calls),2)
    def test_uncertain_outcome_blocks_redispatch(self):
        calls=[]
        def fail(entry): calls.append(entry); raise TimeoutError()
        with self.assertRaises(TimeoutError): f.run(self.entry,self.root,runner=fail,bastion=lambda:True)
        with self.assertRaises(RuntimeError): f.run(self.entry,self.root,runner=fail,bastion=lambda:True)
        self.assertEqual(len(calls),1)
        self.assertEqual(json.loads((self.root/'feed-gway-001.json').read_text())['state'],'uncertain')
    def test_missing_bastion_never_dispatches_or_persists(self):
        self.assertEqual(f.run(self.entry,self.root,runner=lambda e:self.fail(),bastion=lambda:False),'bastion_unavailable')
        self.assertEqual(list(self.root.iterdir()),[])
    def test_shell_injection_is_rejected_before_dispatch(self):
        self.entry['repositories']=['arthexis/repo;touch /tmp/oops']
        with self.assertRaises(ValueError): f.run(self.entry,self.root,runner=lambda e:self.fail(),bastion=lambda:True)
        self.assertEqual(list(self.root.iterdir()),[])

    def test_probe_has_distinct_durable_journal(self):
        entry={'node':'gway-001','days':30,'lead_days':5}
        self.assertEqual(f.run(entry,self.root,probe=True,runner=lambda _: 'not_due',bastion=lambda:True),'not_due')
        self.assertTrue((self.root/'probe-gway-001.json').exists())
        self.assertFalse((self.root/'feed-gway-001.json').exists())

    def test_probe_rejects_other_node(self):
        entry={'node':'gway-002','days':30,'lead_days':5}
        with self.assertRaises(ValueError): f.run(entry,self.root,probe=True,runner=lambda _: self.fail(),bastion=lambda:True)


    def test_probe_records_console_failure_and_blocks_redispatch(self):
        entry = {'node': 'gway-001', 'days': 30, 'lead_days': 5}
        prompt = b'Type gway-001 to provision the isolated health probe: '
        for output, exit_code, reason in (
            (prompt, subprocess.TimeoutExpired('ssh', 5), 'timeout'),
            (prompt, 1, 'ssh_nonzero_exit'),
            (b'private console text', 0, 'confirmation_prompt_missing'),
            (prompt + b'\n{"token":"private test value"}', 0, 'unverified_receipt'),
            (b'x' * 16385, 0, 'console_output_limit'),
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                proc = Mock()
                proc.wait.side_effect = [exit_code, 0]
                def invoke(item):
                    with (patch.object(f.subprocess, 'Popen', return_value=proc) as launch,
                          patch.object(f.select, 'select', return_value=([10], [], [])),
                          patch.object(f.os, 'read', side_effect=[output, b'']),
                          patch.object(f.os, 'write')):
                        try:
                            return f.invoke(item, probe=True)
                        finally:
                            launch.assert_called_once()

                runner = Mock(side_effect=invoke)
                with self.assertRaisesRegex(f.ProbeRenewalFailure, '^' + reason + '$'):
                    f.run(entry, directory, probe=True, runner=runner, bastion=lambda: True)
                with self.assertRaises(f.RenewalUncertain):
                    f.run(entry, directory, probe=True, runner=runner, bastion=lambda: True)
                runner.assert_called_once_with(entry)
                marker = json.loads((Path(directory) / 'probe-gway-001.json').read_text())
                self.assertEqual(set(marker), {'state', 'stage', 'started_at', 'reason'})
                self.assertEqual(marker['state'], 'uncertain')
                self.assertEqual(marker['reason'], reason)
