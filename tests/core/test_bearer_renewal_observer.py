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


class ObserverAuthorityTests(TestCase):
    def test_renewed_observer_survives_registry_writes_without_operator_authority(self):
        from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier, OBSERVER_SCOPE
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry.sqlite"
            registry = BearerRegistry(path)
            with self.assertRaises(PermissionError):
                registry.issue_observer(lifetime=30 * 86400)
            with self.assertRaises(ValueError):
                registry.issue(scope=OBSERVER_SCOPE, operator_approved=True)
            observer = registry.issue_observer(lifetime=30 * 86400, operator_approved=True)
            parent = observer.split("_", 2)[1]
            operator = registry.issue_operator(operator_approved=True)
            registry.issue_health_probe_pair(operator_approved=True)
            registry.issue()
            for verifier in (BearerRegistry(path), BearerVerifier(path)):
                self.assertTrue(verifier.verify(observer, required_scope="gway:read"))
                for scope in ("gway:execute", "gway:health-probe", "gway:feed-publish", OBSERVER_SCOPE):
                    self.assertFalse(verifier.verify(observer, required_scope=scope))
                self.assertTrue(verifier.verify(operator, required_scope="gway:execute"))
                self.assertTrue(verifier.verify(operator, required_scope="gway:read"))
            with self.assertRaises(ValueError):
                registry.issue(scope="gway:read", parent_id=parent)
            with self.assertRaises(ValueError):
                registry.issue_oauth_pair(parent_id=parent, scope="gway:read", client_id="test")
            self.assertTrue(registry.revoke(parent))
            self.assertFalse(BearerVerifier(path).verify(observer))
