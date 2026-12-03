from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from gway_remote import bearer_renewal_observer as coordinator
from gway_remote import observer_provision as o

TOKEN='gwr_'+'b'*24+'_'+'x'*43
class ObserverTests(TestCase):
    def setUp(self): self.calls=[];self.expiry=1001
    def invoke(self,account,action,payload):
        self.calls.append(action)
        if action=='status':return {'configured':True,'credential_id':'a'*24,'expires_at':self.expiry}
        if action=='issue':return {'bearer':TOKEN,'expires_at':1000+29*86400}
        if action=='install':
            self.assertEqual(payload['credential']['state']['bearer'],TOKEN)
            return {'configured':True,'credential_id':'b'*24,'expires_at':1000+29*86400}
        raise AssertionError(action)
    def test_due_provisions_via_private_transport(self):
        result=o.renew(30,10,invoke=self.invoke,now=lambda:1000)
        self.assertEqual(result['renewal'],'rotated');self.assertNotIn(TOKEN,str(result))
        self.assertEqual(self.calls,['status','issue','install'])
    def test_not_due_does_not_issue(self):
        self.expiry=1000+20*86400
        self.assertEqual(o.renew(30,10,invoke=self.invoke,now=lambda:1000)['renewal'],'not_due')
        self.assertEqual(self.calls,['status'])
    def test_lost_delivery_blocks_retry(self):
        with TemporaryDirectory() as tmp:
            calls=[]
            def fail(_):calls.append(1);raise TimeoutError()
            with self.assertRaises(TimeoutError):coordinator.run({'days':30,'lead_days':10},Path(tmp),bastion=lambda:True,runner=fail)
            with self.assertRaises(RuntimeError):coordinator.run({'days':30,'lead_days':10},Path(tmp),bastion=lambda:True,runner=fail)
            self.assertEqual(calls,[1])

    def test_force_can_rotate_early(self):
        self.expiry=1000+20*86400
        self.assertEqual(o.renew(30,10,invoke=self.invoke,now=lambda:1000,force=True)['renewal'],'rotated')
        self.assertEqual(self.calls,['status','issue','install'])
