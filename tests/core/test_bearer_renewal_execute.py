import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from gway_remote import bearer_renewal_execute as r

class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name); self.initial=self.directory/'initial'; self.initial.write_bytes(b'gwr_'+b'a'*24+b'_oldsecret\n'); self.initial.chmod(0o600)
        self.patches=[patch.object(r,'STATE_DIR',self.directory),patch.object(r,'STATE',self.directory/'state.json'),patch.object(r,'INITIAL',self.initial)]
        self.patches.append(patch.object(r,'mail_context',return_value=({},{})))
        for p in self.patches: p.start(); self.addCleanup(p.stop)
        self.old=b'gwr_'+b'a'*24+b'_oldsecret'; self.new=b'gwr_'+b'b'*24+b'_newsecret'
    def status(self, token):
        return {'scope':'gway:execute','active':True,'expires_at':int(time.time())+(r.LEAD-1 if token==self.old else 30*86400),'linked':False}
    def test_due_sends_once_and_waits_for_reconnection(self):
        with patch.object(r,'remote_status',side_effect=self.status),patch.object(r,'issue',return_value=self.new) as issue,patch.object(r,'send') as send:
            r.main(); r.main()
            self.assertEqual(issue.call_count,1); self.assertEqual(send.call_count,1)
            state=json.loads(r.STATE.read_text()); self.assertEqual(state['phase'],'waiting')
            self.assertEqual(r.read_token(Path(state['pending'])),self.new)
    def test_unified_renewal_requires_explicit_policy_and_current_stable_operator(self):
        def status(token):
            return {**self.status(token), 'scope':'gway:execute gway:read',
                    'unified_operator':True, 'operator_principal':'c'*24}
        with patch.object(r,'remote_status',side_effect=status),patch.object(r,'issue',return_value=self.new) as issue,patch.object(r,'send') as send:
            with patch.object(r,'OPERATOR_MODE',False):
                with self.assertRaises(RuntimeError): r.main()
                issue.assert_not_called()
            with patch.object(r,'OPERATOR_MODE',True):
                r.main(); r.main()
                issue.assert_called_once_with(scope=None)
                send.assert_called_once()
                self.assertEqual(json.loads(r.STATE.read_text())['operator_principal'],'c'*24)

    def test_canonical_operator_reconnect_promotes_once_without_reissue(self):
        linked = False

        def status(token):
            return {**self.status(token), 'unified_operator': True,
                    'operator_principal': 'c' * 24, 'linked': linked and token == self.new}

        with patch.object(r, 'OPERATOR_MODE', True), patch.object(r, 'remote_status', side_effect=status), \
                patch.object(r, 'issue', return_value=self.new) as issue, patch.object(r, 'send') as send:
            r.main()
            pending = json.loads(r.STATE.read_text())['pending']
            r.main()
            self.assertEqual(json.loads(r.STATE.read_text())['phase'], 'waiting')
            linked = True
            r.main()
            r.main()
            self.assertEqual(json.loads(r.STATE.read_text()), {'phase': 'current', 'current': pending})
            issue.assert_called_once_with(scope=None)
            send.assert_called_once()

    def test_canonical_scope_requires_bound_operator(self):
        parent = {**self.status(self.old), 'unified_operator': True, 'operator_principal': 'c' * 24}
        with patch.object(r, 'OPERATOR_MODE', True):
            for invalid in ({'operator_principal': None}, {'scope': 'gway:read'},
                            {'unified_operator': False}, {'active': False}):
                with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                    r.validate_renewal_parent({**parent, **invalid})

    def test_operator_policy_cannot_upgrade_legacy_or_change_principal(self):
        with patch.object(r,'OPERATOR_MODE',True),patch.object(r,'remote_status',side_effect=self.status),patch.object(r,'issue') as issue:
            with self.assertRaises(RuntimeError): r.main()
            issue.assert_not_called()
        def status(token):
            return {**self.status(token), 'scope':'gway:execute gway:read',
                    'unified_operator':True, 'operator_principal':('c' if token==self.old else 'd')*24}
        with patch.object(r,'OPERATOR_MODE',True),patch.object(r,'remote_status',side_effect=status),patch.object(r,'issue',return_value=self.new),patch.object(r,'send') as send:
            with self.assertRaises(RuntimeError): r.main()
            send.assert_not_called()
            self.assertEqual(json.loads(r.STATE.read_text())['phase'],'sending')

    def test_uncertain_send_blocks_retry(self):
        with patch.object(r,'remote_status',side_effect=self.status),patch.object(r,'issue',return_value=self.new) as issue,patch.object(r,'send',side_effect=OSError):
            with self.assertRaises(OSError): r.main()
            self.assertEqual(json.loads(r.STATE.read_text())['phase'],'sending')
            with self.assertRaises(RuntimeError): r.main()
            self.assertEqual(issue.call_count,1)
    def test_not_due_does_not_issue_or_send(self):
        with patch.object(r,'remote_status',return_value={'scope':'gway:execute','active':True,'expires_at':int(time.time())+30*86400}),patch.object(r,'issue') as issue,patch.object(r,'send') as send:
            r.main(); issue.assert_not_called(); send.assert_not_called()
    def test_linked_replacement_promotes_and_waits_until_due(self):
        newfile=self.directory/'replacement'; newfile.write_bytes(self.new+b'\n'); newfile.chmod(0o600)
        r.save({'phase':'waiting','pending':str(newfile),'current':str(self.initial)})
        with patch.object(r,'remote_status',return_value={'scope':'gway:execute','active':True,'expires_at':int(time.time())+30*86400,'linked':True}),patch.object(r,'issue') as issue:
            r.main(); issue.assert_not_called()
            self.assertEqual(json.loads(r.STATE.read_text()),{'phase':'current','current':str(newfile)})

if __name__=='__main__': unittest.main()

class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'renewal.toml'
        self.addCleanup(patch.object(r, 'RECIPIENT', r.RECIPIENT).stop)

    def write_policy(self, text, mode=0o600):
        self.path.write_text(text)
        self.path.chmod(mode)

    def test_valid_policy_sets_recipient_and_lead(self):
        self.write_policy('[execute]\nrecipient="user@example.com"\nlead_days=5\n')
        with patch.object(r, 'RECIPIENT', None), patch.object(r, 'LEAD', 1), patch.object(r,'OPERATOR_MODE',False):
            r.configure(self.path)
            self.assertEqual(r.RECIPIENT, 'user@example.com')
            self.assertEqual(r.LEAD, 5 * 86400)

    def test_operator_mode_is_explicit_boolean(self):
        with patch.object(r,'OPERATOR_MODE',False):
            self.write_policy('[execute]\nrecipient="user@example.com"\nlead_days=5\noperator=true\n')
            r.configure(self.path)
            self.assertTrue(r.OPERATOR_MODE)
            self.write_policy('[execute]\nrecipient="user@example.com"\nlead_days=5\noperator="true"\n')
            with self.assertRaises(ValueError): r.configure(self.path)

    def test_permissions_and_unknown_identity_fail_closed(self):
        self.write_policy('[execute]\nrecipient="user@example.com"\nlead_days=5\n', 0o644)
        with self.assertRaises(PermissionError): r.configure(self.path)
        self.write_policy('[execute]\nrecipient="user@example.com"\nlead_days=5\n[probe]\nenabled=true\n')
        with self.assertRaises(ValueError): r.configure(self.path)

class CoordinatorCLITests(unittest.TestCase):
    def test_absent_bastion_defers_without_running_any_identity(self):
        from types import SimpleNamespace
        with patch.object(r,'configure',return_value=(True,[],None,None,[])), \
             patch.object(r.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='absent\n')), \
             patch.object(r,'main') as execute:
            self.assertEqual(r.cli(['run']),0)
            execute.assert_not_called()

    def test_force_requires_selected_identity_before_any_dispatch(self):
        with patch.object(r,'configure',return_value=(True,[],None,None,[])), \
             patch.object(r.subprocess,'run') as call:
            self.assertEqual(r.cli(['run','--force']),1)
            call.assert_not_called()
