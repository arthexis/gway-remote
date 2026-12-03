from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from gway_remote import bearer_renewal_lcd as a
from gway_remote import lcd_renew_prepare as p

OLD='a'*24
NEW='b'*24
TOKEN='gwr_'+NEW+'_'+'x'*43

class PrepareTests(TestCase):
    def setUp(self):
        self.grant={'source':'ocpp-abb-1','targets':['gway-001'],'operations':['lcd.status'],'enabled':True}
        self.calls=[];self.saved=[]
    def invoke(self,action,payload):
        self.calls.append(action)
        if action=='inspect':return {'principal':OLD,'expires_at':2000}
        if action=='issue':return {'credential':TOKEN}
        raise AssertionError(action)
    def test_exact_grant_is_copied_without_revoking_old(self):
        result=p.prepare('ocpp-abb-1',OLD,30,5,invoke=self.invoke,read=lambda:{OLD:self.grant},write=self.saved.append,now=lambda:1000)
        self.assertEqual(result['renewal'],'prepared')
        self.assertEqual(self.saved,[{OLD:self.grant,NEW:self.grant}])
        self.assertEqual(self.calls,['inspect','issue'])
    def test_wrong_origin_or_missing_status_never_issues(self):
        self.grant['operations']=['sound.play']
        with self.assertRaises(PermissionError):p.prepare('ocpp-abb-1',OLD,30,5,invoke=self.invoke,read=lambda:{OLD:self.grant},write=self.saved.append,now=lambda:1000)
        self.assertEqual(self.calls,['inspect']);self.assertEqual(self.saved,[])
    def test_not_due_does_not_issue(self):
        def inspect(action,payload):self.calls.append(action);return {'principal':OLD,'expires_at':90000000}
        result=p.prepare('ocpp-abb-1',OLD,30,5,invoke=inspect,read=lambda:{OLD:self.grant},write=self.saved.append,now=lambda:1000)
        self.assertEqual(result['renewal'],'not_due');self.assertEqual(self.calls,['inspect'])

class LCDCoordinatorTests(TestCase):
    def setUp(self):self.entry={'origin':'ocpp-abb-1','days':30,'lead_days':5}
    def test_candidate_is_only_delivered_to_exact_source(self):
        seen=[]
        def source(origin,payload):
            seen.append((origin,payload))
            if payload['operation']=='status':return {'origin':origin,'credential_id':OLD}
            return {'origin':origin,'credential_id':NEW,'delivered':True}
        def issue(entry,current):return {'origin':entry['origin'],'renewal':'prepared','credential':TOKEN,'previous_id':current}
        self.assertEqual(a.renew(self.entry,source=source,issue=issue),'rotated')
        self.assertEqual(seen[1][1]['expected_id'],OLD);self.assertEqual(seen[1][0],'ocpp-abb-1')
    def test_lost_delivery_is_never_retried(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def fail(_):calls.append(1);raise TimeoutError()
            with self.assertRaises(TimeoutError):a.run(self.entry,Path(tmp),bastion=lambda:True,runner=fail)
            with self.assertRaises(RuntimeError):a.run(self.entry,Path(tmp),bastion=lambda:True,runner=fail)
            self.assertEqual(calls,[1])
    def test_unapproved_host_rejected(self):
        self.entry['origin']='example.com'
        with self.assertRaises(ValueError):a.validate(self.entry)

    def test_force_issues_before_window(self):
        grant={'source':'ocpp-abb-1','targets':['gway-001'],'operations':['lcd.status'],'enabled':True}
        calls=[]
        def issue(action,payload):
            calls.append(action)
            return {'principal':OLD,'expires_at':90000000} if action=='inspect' else {'credential':TOKEN}
        result=p.prepare('ocpp-abb-1',OLD,30,5,invoke=issue,read=lambda:{OLD:grant},write=lambda value:None,now=lambda:1000,force=True)
        self.assertEqual(result['renewal'],'prepared');self.assertEqual(calls,['inspect','issue'])
