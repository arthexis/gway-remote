import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from gway_remote import lcd_renew_source as s

class SourceRenewalTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name);self.root=self.home/'.config/gway-lcd-sound';self.root.mkdir(parents=True,mode=0o700)
        self.old='gwr_'+'a'*24+'_'+'b'*43;self.new='gwr_'+'c'*24+'_'+'d'*43
        cfg={'schema':1,'origin':'ocpp-abb-1','url':s.URL,'token_file':str(self.root/'server-source.token')}
        (self.root/'server-source.json').write_text(json.dumps(cfg));(self.root/'server-source.json').chmod(0o600)
        (self.root/'server-source.token').write_text(self.old);(self.root/'server-source.token').chmod(0o600)
    def test_verified_swap_preserves_source_and_permissions(self):
        seen=[]
        result=s.install('ocpp-abb-1','a'*24,self.new,home=self.home,verifier=lambda origin,token:seen.append((origin,token)))
        self.assertEqual(result,{'origin':'ocpp-abb-1','credential_id':'c'*24,'delivered':True})
        self.assertEqual(seen,[('ocpp-abb-1',self.new)])
        self.assertEqual((self.root/'server-source.token').read_text().strip(),self.new)
        self.assertEqual((self.root/'server-source.token').stat().st_mode&0o777,0o600)
    def test_denied_or_changed_identity_does_not_replace(self):
        with self.assertRaises(PermissionError):s.install('ocpp-abb-1','f'*24,self.new,home=self.home,verifier=lambda *a:self.fail())
        def denied(*args): raise PermissionError('not authorized')
        with self.assertRaises(PermissionError):s.install('ocpp-abb-1','a'*24,self.new,home=self.home,verifier=denied)
        self.assertEqual((self.root/'server-source.token').read_text(),self.old)

    def test_verification_is_status_only_and_receipt_bound(self):
        import io
        def open_request(request, timeout):
            body=json.loads(request.data)
            self.assertEqual((body['device'],body['action'],body['arguments']),('lcd','status',{}))
            payload={'origin':'ignored','source':body['origin'],'node':body['node'],
                     'request_id':body['request_id'],'status':'succeeded'}
            class Response(io.BytesIO):
                status=200
                def __enter__(self):return self
                def __exit__(self,*args):self.close()
            return Response(json.dumps(payload).encode())
        s.verify('ocpp-abb-1',self.new,opener=open_request)
