import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from gway_remote import activity_feed_provision as p
from gway_remote import activity_feed_provision_node as n

ROOT="a"*24
CHILD="b"*24
TOKEN="gwr_"+CHILD+"_"+"x"*43

class ProvisionTest(TestCase):
    def test_success_and_exact_scope(self):
        grants={}
        calls=[]
        def child(account,action,payload):
            calls.append(action)
            if action=="status": return {"configured":False}
            if action=="issue": return {"principal":ROOT,"credential":TOKEN}
            if action=="install":
                self.assertEqual(payload["credential"],TOKEN)
                return {"configured":True,"principal":ROOT,"credential_id":CHILD,"delivered":True}
        result=p.provision("gway-001",["arthexis/gway-remote"],30,child=child,read=lambda:grants,save=grants.update)
        self.assertEqual(calls,["status","issue","install"])
        self.assertEqual(grants[ROOT]["nodes"],["gway-001"])
        self.assertNotIn(TOKEN,str(result))
        self.assertEqual(result["scope"],"gway:feed-publish")

    def test_uncertain_install_preserves_child_for_reconciliation(self):
        grants={}
        calls=[]
        def child(account,action,payload):
            if action=="status": return {"configured":False}
            if action=="issue": return {"principal":ROOT,"credential":TOKEN}
            if action=="install": raise RuntimeError("uncertain")
            calls.append(payload["id"])
        with self.assertRaises(RuntimeError):
            p.provision("gway-001",["arthexis/gway-remote"],30,child=child,read=lambda:grants,save=grants.update)
        self.assertEqual(calls,[])
        self.assertIn(ROOT,grants)

    def test_node_private_pointer_after_verified_delivery(self):
        if os.geteuid()==0: self.skipTest("installation owner test requires nonroot")
        with TemporaryDirectory() as temp:
            home=Path(temp)
            def publisher(cfg):
                self.assertEqual(Path(cfg["token_file"]).stat().st_mode & 0o777,0o600)
                return lambda value:"delivered"
            result=n.install("gway-001",ROOT,TOKEN,home=home,publisher=publisher)
            self.assertTrue(result["delivered"])
            self.assertEqual(n.status("gway-001",home=home)["credential_id"],CHILD)
            self.assertEqual((home/".config/gway-remote/feed.json").stat().st_mode & 0o777,0o600)
            with self.assertRaises(PermissionError):
                n.install("gway-001","c"*24,TOKEN,home=home,publisher=publisher)

    def test_wrong_policy_and_noninteractive_console(self):
        with self.assertRaises(ValueError): p.grant("gway-001",["arthexis/*"])
        with patch.object(p.sys.stdin,"isatty",return_value=False):
            self.assertEqual(p.main(["gway-001","--repository","arthexis/gway-remote"]),1)

    def test_failed_delivery_preserves_old_pointer(self):
        if os.geteuid()==0: self.skipTest("installation owner test requires nonroot")
        with TemporaryDirectory() as temp:
            home=Path(temp)
            n.install("gway-001",ROOT,TOKEN,home=home,publisher=lambda cfg:lambda value:"delivered")
            other="d"*24
            with self.assertRaises(RuntimeError):
                n.install("gway-001",ROOT,"gwr_"+other+"_"+"y"*43,home=home,
                          publisher=lambda cfg:lambda value:"retry")
            self.assertEqual(n.status("gway-001",home=home)["credential_id"],CHILD)
            self.assertFalse((home/".config/gway-remote"/("feed-token-"+other)).exists())

    def test_rotation_uses_existing_principal_and_revokes_old_after_ack(self):
        policy=p.grant("gway-001",["arthexis/gway-remote"])
        old="d"*24
        calls=[]
        def child(account,action,payload):
            calls.append((action,payload.get("principal"),payload.get("id")))
            if action=="status": return {"configured":True,"principal":ROOT,"credential_id":old}
            if action=="issue": return {"principal":ROOT,"credential":TOKEN}
            if action=="install": return {"configured":True,"principal":ROOT,"credential_id":CHILD,"delivered":True}
            return {"verified":True}
        result=p.provision("gway-001",["arthexis/gway-remote"],30,child=child,read=lambda:{ROOT:policy},
                           save=lambda grants:self.fail("rotation must preserve grant"))
        self.assertTrue(result["rotation"])
        self.assertEqual(calls,[("status",None,None),("check-child",ROOT,old),("issue",ROOT,None),("install",ROOT,None),("revoke",ROOT,old)])

    def test_revocation_checks_actual_registry_lineage_and_scope(self):
        from gway_remote.mcp_bearer import BearerRegistry
        with TemporaryDirectory() as temp:
            registry=BearerRegistry(Path(temp)/"auth.sqlite")
            root=registry.issue(scope="gway:feed-publish",operator_approved=True)
            parent=root.split("_",2)[1]
            other=registry.issue(scope="gway:feed-publish",operator_approved=True)
            other_id=other.split("_",2)[1]
            child=registry.issue(scope="gway:feed-publish",parent_id=parent)
            key=child.split("_",2)[1]
            execute=registry.issue(scope="gway:execute",operator_approved=True)
            execute_id=execute.split("_",2)[1]
            for principal, target in ((parent,parent),(other_id,key),(parent,execute_id)):
                with self.assertRaises(PermissionError):
                    p.check_child(registry,principal,target,revoke=True)
            self.assertTrue(registry.verify(execute,required_scope="gway:execute"))
            self.assertTrue(registry.verify(child,required_scope="gway:feed-publish"))
            self.assertEqual(p.check_child(registry,parent,key),{"verified":True})
            p.check_child(registry,parent,key,revoke=True)
            self.assertFalse(registry.verify(child,required_scope="gway:feed-publish"))
            self.assertTrue(registry.verify(root,required_scope="gway:feed-publish"))
            self.assertTrue(registry.verify(other,required_scope="gway:feed-publish"))

class FeedRenewalTest(TestCase):
    def setUp(self):
        self.node = 'gway-001'
        self.repos = ['arthexis/gway-remote']
        self.policy = p.grant(self.node, self.repos)
        self.calls = []
        self.expiry = 1000 + 86400 * 20
        self.parent_expiry = 1000 + 86400 * 90

    def child(self, account, action, payload):
        self.calls.append(action)
        if action == 'status': return {'configured': True, 'principal': ROOT, 'credential_id': CHILD}
        if action == 'inspect-child': return {'verified': True, 'active': True, 'parent_active': True, 'expires_at': self.expiry, 'parent_expires_at': self.parent_expiry}
        if action == 'renew-parent': return {'renewed':True,'parent_expires_at':1000+86400*90}
        raise AssertionError('unexpected credential mutation: ' + action)

    def run_renewal(self):
        return p.renew_existing(self.node, self.repos, 30, 5, child=self.child,
                                read=lambda: {ROOT:self.policy}, now=lambda: 1000)

    def test_not_due_does_not_issue(self):
        self.assertEqual(self.run_renewal()['renewal'], 'not_due')
        self.assertEqual(self.calls, ['status', 'inspect-child'])

    def test_due_calls_existing_verified_rotation(self):
        self.expiry = 1000 + 86400
        with patch.object(p, 'provision', return_value={'rotation':True}) as rotation:
            self.assertEqual(self.run_renewal()['renewal'], 'rotated')
            rotation.assert_called_once()

    def test_expiring_parent_is_renewed_before_child_rotation(self):
        self.expiry = 1000 + 86400
        self.parent_expiry = 1000 + 86400 * 10
        with patch.object(p, 'provision', return_value={'rotation':True}) as rotation:
            self.assertEqual(self.run_renewal()['renewal'], 'rotated')
            rotation.assert_called_once()
        self.assertEqual(self.calls, ['status','inspect-child','renew-parent'])

class ParentRenewalTest(TestCase):
    def test_renews_only_active_undelegated_feed_parent(self):
        from types import SimpleNamespace
        from gway_remote.mcp_bearer import BearerRegistry
        import time
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/'credentials.sqlite3';registry=BearerRegistry(db)
            root=registry.issue(scope='gway:feed-publish',operator_approved=True,lifetime=86400).split('_',2)[1]
            other=registry.issue(scope='gway:execute',operator_approved=True,lifetime=86400).split('_',2)[1]
            delegated=registry.issue(scope='gway:feed-publish',parent_id=root,lifetime=3600).split('_',2)[1]
            with patch.object(p,'DATABASE',db), patch.object(p.os,'geteuid',return_value=123), \
                 patch.object(p.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=123)):
                result=p.internal('renew-parent',{'principal':root})
                self.assertGreater(result['parent_expires_at'],int(time.time())+89*86400)
                for principal in (other,delegated):
                    with self.assertRaises(PermissionError):p.internal('renew-parent',{'principal':principal})
                registry.revoke(root)
                with self.assertRaises(PermissionError):p.internal('renew-parent',{'principal':root})

    def test_force_rotates_before_window_without_changing_policy(self):
        policy=p.grant('gway-001',['arthexis/gway-remote'])
        def child(account,action,payload):
            if action=='status':return {'configured':True,'principal':ROOT,'credential_id':CHILD}
            if action=='inspect-child':return {'verified':True,'active':True,'parent_active':True,'expires_at':1000+20*86400,'parent_expires_at':1000+90*86400}
            raise AssertionError(action)
        with patch.object(p,'provision',return_value={'rotation':True}) as provision:
            result=p.renew_existing('gway-001',['arthexis/gway-remote'],30,5,child=child,read=lambda:{ROOT:policy},now=lambda:1000,force=True)
            self.assertEqual(result['renewal'],'rotated');provision.assert_called_once()
