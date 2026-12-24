"""The external probe reports only fixed classes, never secrets or node data."""
import importlib.util
import io
import json
from pathlib import Path
from email.message import Message
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

path = Path(__file__).resolve().parents[2] / 'scripts/mcp-external-health.py'
spec = importlib.util.spec_from_file_location('mcp_external_health_690', path)
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)


class Response(io.BytesIO):
    status = 200


class ExternalHealthTests(unittest.TestCase):
    def state(self, expires=9999):
        return {'client_id': 'observer-client', 'access_token': 'access-private',
                'refresh_token': 'refresh-private', 'expires_at': expires,
                'refresh_state': 'ready', 'parent_expires_at': 9999999}

    def test_private_credential_file_and_symlink_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            credential = folder / 'token'
            credential.write_text(json.dumps(self.state()))
            credential.chmod(0o600)
            self.assertEqual(health.access_token(credential, now=lambda: 1000), 'access-private')
            credential.chmod(0o644)
            with self.assertRaises(ValueError):
                health.access_token(credential)
            credential.chmod(0o600)
            link = folder / 'link'
            link.symlink_to(credential)
            with self.assertRaises(OSError):
                health.access_token(link)
            folder.chmod(0o777)
            with self.assertRaises(ValueError):
                health.access_token(credential)

    def test_rotation_persists_new_pair_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            credential = Path(tmp) / 'oauth.json'
            credential.write_text(json.dumps(self.state(expires=1000)))
            credential.chmod(0o600)
            payload = {'scope': 'gway:read', 'token_type': 'Bearer', 'expires_in': 3600,
                       'access_token': 'new-access', 'refresh_token': 'new-refresh'}
            token = health.access_token(credential, now=lambda: 1000,
                opener=lambda *a, **kw: Response(json.dumps(payload).encode()))
            self.assertEqual(token, 'new-access')
            stored = json.loads(credential.read_text())
            self.assertEqual(stored['refresh_token'], 'new-refresh')
            self.assertEqual(stored['refresh_state'], 'ready')
            self.assertEqual(credential.stat().st_mode & 0o777, 0o600)

    def test_uncertain_refresh_is_never_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            credential = Path(tmp) / 'oauth.json'
            credential.write_text(json.dumps(self.state(expires=1000)))
            credential.chmod(0o600)
            calls = []
            def unavailable(*args, **kwargs):
                calls.append(1)
                raise TimeoutError('private exception')
            for _ in range(2):
                with self.assertRaises(health.RefreshUncertain):
                    health.access_token(credential, now=lambda: 1000, opener=unavailable)
            self.assertEqual(len(calls), 1)
            self.assertEqual(json.loads(credential.read_text())['refresh_state'], 'uncertain')

    def test_refresh_with_broader_scope_is_rejected_without_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            credential = Path(tmp) / 'oauth.json'
            credential.write_text(json.dumps(self.state(expires=1000)))
            credential.chmod(0o600)
            payload = {'scope': 'gway:execute', 'token_type': 'Bearer', 'expires_in': 3600,
                       'access_token': 'bad-access', 'refresh_token': 'bad-refresh'}
            with self.assertRaises(health.RefreshUncertain):
                health.access_token(credential, now=lambda: 1000,
                    opener=lambda *a, **kw: Response(json.dumps(payload).encode()))
            self.assertEqual(json.loads(credential.read_text())['refresh_state'], 'uncertain')

    def test_expiring_parent_never_reports_healthy(self):
        with patch.object(health, 'read_service_bearer', return_value=None), \
             patch.object(health, 'access_token', return_value='private'), \
             patch.object(health, 'probe', return_value='ok'), \
             patch.object(health, '_read_state', return_value={'parent_expires_at': 1001}), \
             patch.object(health.time, 'time', return_value=1000), \
             patch('builtins.print') as report:
            self.assertEqual(health.main(), 1)
            self.assertEqual(json.loads(report.call_args.args[0])['status'], 'credential_expiring')

    def read_bearer_state(self):
        return {'bearer': 'gwr_' + '0' * 24 + '_' + 'a' * 43,
                'expires_at': 1000 + 30 * 86400}

    def test_bearer_persists_only_after_scope_denial_and_read_probe(self):
        fake = self.read_bearer_state()
        seen = []
        def opener(request, timeout):
            payload = json.loads(request.data)
            seen.append(payload['params']['name'])
            self.assertEqual(request.get_header('Authorization'), 'Bearer ' + fake['bearer'])
            if payload['params']['name'] == 'node_exec_diagnostic':
                self.assertEqual(payload['params']['arguments'], {})
                result = {'isError': True, 'content': [{'type': 'text',
                    'text': 'Execution requires gway:execute authorization.'}],
                    '_meta': {'mcp/www_authenticate': ['Bearer scope="gway:execute"']}}
            else:
                self.assertEqual(payload['params']['name'], 'node_list')
                result = {'content': [{'type': 'text', 'text': json.dumps({
                    'schema': 1, 'nodes': [], 'watchtower_monitor': {'status': 'ok'}})}]}
            return Response(json.dumps({'id': 1, 'result': result}).encode())
        with tempfile.TemporaryDirectory() as tmp:
            credential = Path(tmp) / 'service-bearer.json'
            self.assertIsNone(health.read_service_bearer(credential))
            health.install_read_bearer(fake, credential, now=lambda: 1000, opener=opener)
            self.assertEqual(health.read_service_bearer(credential), fake)
            self.assertEqual(credential.stat().st_mode & 0o777, 0o600)
            self.assertEqual(seen, ['node_exec_diagnostic', 'node_list'])
            link = Path(tmp) / 'link'
            link.symlink_to(credential)
            with self.assertRaises(OSError):
                health.read_service_bearer(link)
            link.unlink()
            link.hardlink_to(credential)
            with self.assertRaises(ValueError):
                health.read_service_bearer(credential)
            link.unlink()
            credential.chmod(0o644)
            with self.assertRaises(ValueError):
                health.read_service_bearer(credential)

    def test_missing_execute_scope_challenge_refuses_installation(self):
        fake = self.read_bearer_state()
        reply = Response(b'{"id":1,"result":{"isError":true,"content":[{"type":"text","text":"Execution request rejected"}]}}')
        with tempfile.TemporaryDirectory() as tmp:
            credential = Path(tmp) / 'service-bearer.json'
            with self.assertRaisesRegex(ValueError, 'check failed'):
                health.install_read_bearer(fake, credential, now=lambda: 1000,
                                          opener=lambda *a, **kw: reply)
            self.assertFalse(credential.exists())

    def test_service_mode_never_refreshes_or_falls_back(self):
        fake = self.read_bearer_state()
        for outcome in ('ok', 'credential_unavailable', 'authentication_failed'):
            with self.subTest(outcome=outcome), \
                 patch.object(health, 'read_service_bearer', return_value=fake), \
                 patch.object(health, 'service_bearer_check', return_value=outcome), \
                 patch.object(health, 'access_token') as oauth, \
                 patch('builtins.print') as report:
                self.assertEqual(health.main(), int(outcome != 'ok'))
                oauth.assert_not_called()
                self.assertEqual(json.loads(report.call_args.args[0]), {'status': outcome})
        with patch.object(health, 'read_service_bearer', side_effect=ValueError), \
             patch.object(health, 'access_token') as oauth, patch('builtins.print'):
            self.assertEqual(health.main(), 1)
            oauth.assert_not_called()

    def test_expired_service_bearer_is_not_sent(self):
        fake = self.read_bearer_state()
        with patch.object(health, 'probe') as probe:
            self.assertEqual(health.service_bearer_check(fake, now=lambda: fake['expires_at']),
                             'credential_unavailable')
            probe.assert_not_called()

    def test_authenticated_node_list(self):
        seen = []
        def open_request(request, timeout):
            seen.append((request.get_method(), json.loads(request.data), timeout))
            response = {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [
                {'type': 'text', 'text': json.dumps({'schema': 1, 'nodes': [],
                                                    'watchtower_monitor': {'status': 'ok'}})}]}}
            return Response(json.dumps(response).encode())
        self.assertEqual(health.probe('private-token', opener=open_request), 'ok')
        self.assertEqual(seen[0][1]['params']['name'], 'node_list')
        self.assertNotIn('private-token', repr(seen))

    def test_watchtower_monitor_failure_and_unknown_fail_the_external_check(self):
        for status, expected in (('failed', 'watchtower_monitor_failed'),
                                 ('unknown', 'watchtower_monitor_unavailable')):
            response = {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [
                {'type': 'text', 'text': json.dumps({'schema': 1, 'nodes': [],
                                                    'watchtower_monitor': {'status': status}})}]}}
            with self.subTest(status=status):
                self.assertEqual(health.probe('private-token', opener=lambda *a, **kw:
                    Response(json.dumps(response).encode())), expected)

    def test_missing_watchtower_projection_does_not_claim_healthy(self):
        response = {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [
            {'type': 'text', 'text': json.dumps({'schema': 1, 'nodes': []})}]}}
        self.assertEqual(health.probe('private-token', opener=lambda *a, **kw:
            Response(json.dumps(response).encode())), 'watchtower_monitor_unavailable')

    def test_http_auth_and_tool_errors_are_distinct(self):
        def denied(*args, **kwargs):
            raise HTTPError('private-url', 401, 'private', {}, None)
        self.assertEqual(health.probe('private-token', opener=denied), 'authentication_failed')
        self.assertEqual(health.probe('private-token', opener=lambda *a, **kw:
            Response(b'{"id":1,"result":{"isError":true}}')), 'tool_failed')


class ExtendedHealthTests(unittest.TestCase):
    def fixture(self, fail_at=None, error=None):
        seen=[]
        names=['agentops__daily_health_status','agentops__status','android__status']
        def open_request(request, timeout):
            doc=json.loads(request.data)
            if not request.has_header('Authorization'):
                raise HTTPError('private-url',401,'private',{},None)
            method=doc['method']; params=doc['params']
            seen.append((method,params))
            if (params.get('name') if method=='tools/call' else method)==fail_at:
                raise error
            if method=='initialize':
                result={'protocolVersion':'2025-03-26'}
            elif method=='tools/list':
                result={'tools':[{'name':n,'inputSchema':{'properties':{'node':{}}}} for n in names]}
            else:
                name=params['name']
                payload={'tools':[{'name':n,'required_scope':'gway:read','nodes':['gway-001','gway-004'] if n=='agentops__status' else ['gway-001']} for n in names]} if name=='mcp_catalog_inspect' else {'schedule':{'id':'gway-001-daily-health'}} if name==names[0] else {'node':'gway-001','status':'preview_only','authorization':{'required_scope':'gway:execute'}} if name=='node_exec_preview' else {'private':'never-publish'}
                result={'content':[{'type':'text','text':json.dumps(payload)}]}
            return Response(json.dumps({'id':1,'result':result}).encode())
        return open_request,seen

    def test_fixed_calls_and_no_secrets_in_report(self):
        open_request,seen=self.fixture()
        report=health.extended_probe('private-token',opener=open_request)
        self.assertEqual(report,{'anonymous':'denied','read':'ok','optional_failures':0,'optional_checked':3})
        self.assertIn(('tools/call',{'name':'agentops__status','arguments':{'node':'gway-004'}}),seen)
        self.assertNotIn('private',repr(report))

    def test_http_failure_reports_the_fixed_step_and_exact_status(self):
        for rpc,stage,status in (
            ('initialize','initialize',429),
            ('tools/list','tools_list',502),
            ('mcp_catalog_inspect','catalog_inspect',503),
            ('agentops__daily_health_status','daily_health_status',502),
            ('node_exec_preview','exec_preview',503),
        ):
            with self.subTest(stage=stage,status=status):
                error=HTTPError('private-url',status,'private-message',{},io.BytesIO(b'private-body'))
                opener,_=self.fixture(rpc,error)
                report=health.extended_probe('private-token',opener=opener)
                self.assertEqual(report,{
                    'anonymous':'denied','read':'http_failure','optional_failures':0,'optional_checked':0,
                    'read_failure_stage':stage,'read_http_status':status,
                })
                self.assertTrue(error.fp.closed)

    def test_gateway_correlation_headers_are_status_bound_and_validated(self):
        for status,header,values,expected in (
            (403,'X-Gway-Request-ID',['a'*32],{'read_request_id':'a'*32}),
            (502,'X-Gway-Incident-ID',['b'*24],{'read_incident_id':'b'*24}),
            (503,'X-Gway-Incident-ID',['c'*24,'d'*24],{}),
            (502,'X-Gway-Incident-ID',['private-header'],{}),
            (429,'X-Gway-Request-ID',['e'*32],{}),
            (403,'X-Gway-Incident-ID',['f'*24],{}),
        ):
            with self.subTest(status=status,header=header,values=values):
                headers=Message()
                for value in values:
                    headers[header]=value
                headers['X-Other']='private-header'
                error=HTTPError('private-url',status,'private-message',headers,io.BytesIO(b'private-body'))
                opener,_=self.fixture('node_exec_preview',error)
                report=health.extended_probe('private-token',opener=opener)
                self.assertEqual(report['read'],'authorization' if status==403 else 'http_failure')
                self.assertEqual({k:v for k,v in report.items()
                                  if k in ('read_request_id','read_incident_id')},expected)
                self.assertNotIn('private',repr(report))

    def test_transport_failure_has_a_stage_but_no_http_status(self):
        opener,_=self.fixture('tools/list',TimeoutError('private'))
        report=health.extended_probe('private-token',opener=opener)
        self.assertEqual(report['read'],'transport_or_protocol')
        self.assertEqual(report['read_failure_stage'],'tools_list')
        self.assertNotIn('read_http_status',report)
        self.assertNotIn('private',repr(report))

    def test_optional_http_failure_does_not_change_required_read_result(self):
        opener,_=self.fixture('android__status',HTTPError('private-url',502,'private',{},None))
        report=health.extended_probe('private-token',opener=opener)
        self.assertEqual(report,{'anonymous':'denied','read':'ok',
                                 'optional_failures':1,'optional_checked':3})

    def test_projection_replaces_failure_details_on_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'status.json'
            fail,_=self.fixture('initialize',HTTPError('private-url',503,'private',{},None))
            success,_=self.fixture()
            health.publish_extended('private',path=path,now=lambda:1000,
                                    probe=lambda token: health.extended_probe(token,opener=fail))
            view=json.loads(path.read_text())
            self.assertEqual((view['schema'],view['read_failure_stage'],view['read_http_status']),
                             (1,'initialize',503))
            health.publish_extended('private',path=path,now=lambda:1001,
                                    probe=lambda token: health.extended_probe(token,opener=success))
            view=json.loads(path.read_text())
            self.assertEqual(view['read'],'ok')
            self.assertNotIn('read_failure_stage',view)
            self.assertNotIn('read_http_status',view)

    def test_projection_caches_healthy_but_not_failure_or_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'status.json'; calls=[]
            def healthy(token):
                calls.append(1)
                return {'anonymous':'denied','read':'ok','optional_failures':0,'optional_checked':3}
            health.publish_extended('private',path=path,now=lambda:1000,probe=healthy)
            health.publish_extended('private',path=path,now=lambda:1100,probe=healthy)
            self.assertEqual(len(calls),1)
            health.publish_extended(None,base_status='credential_unavailable',path=path,now=lambda:1200,probe=healthy)
            self.assertEqual(json.loads(path.read_text())['read'],'authorization')
            self.assertEqual(path.stat().st_mode&0o777,0o644)
            health.publish_extended('private',path=path,now=lambda:1300,probe=healthy)
            self.assertEqual(len(calls),2)


class FederatedEnvelopeTests(unittest.TestCase):
    @staticmethod
    def wrap(payload, **extra):
        return {'content':[{'type':'text','text':json.dumps(payload)}],**extra}

    def test_builtin_and_federated(self):
        payload={'schedule':{'id':'gway-001-daily-health'}}
        self.assertEqual(health.decode_tool_result(self.wrap(payload)),payload)
        self.assertEqual(health.decode_tool_result(self.wrap(self.wrap(payload))),payload)

    def test_reject_nested_error_and_third_envelope(self):
        for v in (self.wrap(self.wrap({},isError=True)),self.wrap(self.wrap(self.wrap({}))),self.wrap({'error':'private'}),{'content':[]}):
            with self.subTest():
                with self.assertRaises(ValueError):
                    health.decode_tool_result(v)


class ExecutionProjectionTests(unittest.TestCase):
    def test_retired_claim_is_observed_before_monitor_submits_fresh_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status, token = root/'status.json', root/'probe-oauth.json'
            state = {'client_id': 'gway-health-probe-001',
                     'access_token': 'gwr_'+'a'*24+'_'+'b'*43,
                     'refresh_token': 'gwf_'+'a'*24+'_'+'c'*43, 'parent_id': 'd'*24,
                     'parent_expires_at': 99999, 'expires_at': 9999, 'refresh_state': 'ready'}
            old = 'a'*32
            health._write_state(token, state)
            health._write_state(root/'probe-pending.json',
                                {'parent_id': state['parent_id'], 'request_id': old})
            calls = []

            def probe(secret, *, rid, submit):
                calls.append((rid, submit))
                if rid == old:
                    return 'execution_unverified', 'receipt_missing', True
                return 'ok', None, True

            for stamp in (1000, 2000):
                health.publish_execution(path=status, token_path=token, now=lambda: stamp,
                                         get_token=lambda *a, **kw: state['access_token'],
                                         probe=probe, catalog=lambda _: None)
            self.assertEqual(calls[0], (old, False))
            self.assertTrue(calls[1][1])
            self.assertNotEqual(calls[1][0], old)
            self.assertEqual(json.loads(status.read_text())['execute'], 'ok')

    def test_pending_nonce_is_reconciled_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'status.json';token=root/'probe-oauth.json'
            state={'client_id':'gway-health-probe-001','access_token':'gwr_'+'a'*24+'_'+'b'*43,'refresh_token':'gwf_'+'a'*24+'_'+'c'*43,'parent_id':'d'*24,'parent_expires_at':99999,'expires_at':9999,'refresh_state':'ready'}
            health._write_state(token,state);calls=[]
            def probe(secret,*,rid,submit):
                calls.append((rid,submit));return ('exec_infra_failure','ssh_transport',False) if submit else ('ok',None,True)
            for stamp in (1000,1100,2000):
                health.publish_execution(path=path,token_path=token,now=lambda:stamp,get_token=lambda *a,**kw:state['access_token'],probe=probe,catalog=lambda _:None)
            self.assertEqual(len(calls),2);self.assertEqual(calls[0][0],calls[1][0]);self.assertEqual([x[1] for x in calls],[True,False])
            self.assertFalse((root/'probe-pending.json').exists());self.assertEqual(json.loads(path.read_text())['execute'],'ok');self.assertNotIn(calls[0][0],path.read_text())


class ProbeInstallDeliveryTests(unittest.TestCase):
    def test_fixed_install_private_and_no_replace(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'probe-oauth.json';now=int(time.time())
            state={'client_id':'gway-health-probe-001','access_token':'gwr_'+'a'*24+'_'+'b'*43,'refresh_token':'gwf_'+'a'*24+'_'+'c'*43,'parent_id':'d'*24,'parent_expires_at':now+86400,'expires_at':now+3600,'refresh_state':'ready'}
            self.assertEqual(health.probe_install_status(path),{'configured':False})
            receipt=health.install_probe_state(state,path)
            self.assertEqual(receipt['parent_id'],state['parent_id'])
            self.assertNotIn('access_token',receipt);self.assertNotIn('refresh_token',receipt)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            with self.assertRaises(PermissionError):health.install_probe_state(state,path)
            self.assertEqual(json.loads(path.read_text()),state)

    def test_pending_identity_not_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'probe-oauth.json';(path.parent/'probe-pending.json').write_text('{}')
            with self.assertRaises(PermissionError):health.probe_install_status(path)

class ProbeReplacementTests(unittest.TestCase):
    def state(self, parent):
        return {'client_id':'gway-health-probe-001', 'access_token':'gwr_'+'a'*24+'_'+'b'*43,
                'refresh_token':'gwf_'+'a'*24+'_'+'c'*43, 'parent_id':parent,
                'parent_expires_at':100000, 'expires_at':3000, 'refresh_state':'ready'}

    def test_swap_requires_matching_idle_parent_and_preserves_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'probe-oauth.json'
            old=self.state('d'*24); new=self.state('e'*24)
            health._write_state(path,old)
            pending=path.parent/'probe-pending.json'; pending.write_text('{}')
            with self.assertRaises(PermissionError):
                health.replace_probe_state(new,'d'*24,path,now=lambda:1000)
            self.assertEqual(json.loads(path.read_text()),old)
            pending.unlink()
            with self.assertRaises(PermissionError):
                health.replace_probe_state(new,'f'*24,path,now=lambda:1000)
            self.assertEqual(json.loads(path.read_text()),old)
            receipt=health.replace_probe_state(new,'d'*24,path,now=lambda:1000)
            self.assertEqual(receipt['parent_id'],'e'*24)
            self.assertEqual(json.loads(path.read_text()),new)

    def test_uncertain_refresh_with_pending_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'probe-oauth.json'
            old=self.state('d'*24); old['refresh_state']='uncertain'
            health._write_state(path,old)
            (path.parent/'probe-pending.json').write_text('{}')
            with self.assertRaises(PermissionError):
                health.replace_probe_state(self.state('e'*24),'d'*24,path,now=lambda:1000)
            self.assertEqual(json.loads(path.read_text()),old)

class ObserverReplacementTests(unittest.TestCase):
    def test_replacement_rejects_changed_identity_before_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'service-bearer.json'
            old={'bearer':'gwr_'+'a'*24+'_'+'b'*43,'expires_at':1000000}
            new={'bearer':'gwr_'+'c'*24+'_'+'d'*43,'expires_at':1000000}
            health._write_state(path,old)
            with self.assertRaises(PermissionError):
                health.install_read_bearer(new,path,now=lambda:1000,expected_id='e'*24,opener=lambda *args,**kwargs:self.fail('network call'))
            self.assertEqual(health.read_service_bearer(path),old)

class ProbeAdmissionRaceTests(unittest.TestCase):
    def test_rotated_token_cannot_dispatch_under_new_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); token=root/'probe-oauth.json'; projection=root/'status.json'
            state={'client_id':'gway-health-probe-001','access_token':'gwr_'+'a'*24+'_'+'b'*43,
                   'refresh_token':'gwf_'+'a'*24+'_'+'c'*43,'parent_id':'d'*24,
                   'parent_expires_at':100000,'expires_at':3000,'refresh_state':'ready'}
            health._write_state(token,state); calls=[]
            health.publish_execution(path=projection,token_path=token,now=lambda:1000,
                                     get_token=lambda *a,**kw:'stale-token',
                                     catalog=lambda token:calls.append('catalog'),
                                     probe=lambda *a,**kw:calls.append('probe'))
            self.assertEqual(calls,[])
            self.assertFalse((root/'probe-pending.json').exists())
            self.assertEqual(json.loads(projection.read_text())['execute'],'credential_unavailable')


class ObserverScopeChallengeTests(unittest.TestCase):
    def test_only_correlated_scope_challenge_and_mirrored_guidance(self):
        from gway_remote.execution_health import guidance
        from gway_remote.mcp_bearer_gateway import AUTH_CHALLENGE, _visible_guidance
        result = {'content': [{'type': 'text',
                  'text': 'Execution requires gway:execute authorization.'}],
                  'isError': True,
                  '_meta': {'mcp/www_authenticate': [AUTH_CHALLENGE],
                            'gway/recovery': guidance('auth_scope')}}
        _visible_guidance(result)

        def check():
            raw = json.dumps({'id': 1, 'result': result}).encode()
            return health.read_bearer_has_no_execute('test', opener=lambda *a, **kw: Response(raw))

        self.assertTrue(check())
        result['content'].append({'type': 'text', 'text': 'extra'})
        self.assertFalse(check())
        result['content'].pop()
        result['content'][1]['text'] = 'unrelated'
        self.assertFalse(check())
        result['content'].pop()
        result['_meta']['gway/recovery'] = guidance('outcome_unknown')
        _visible_guidance(result)
        self.assertFalse(check())
        result['content'].pop()
        result['_meta']['gway/recovery'] = guidance('auth_scope')
        _visible_guidance(result)
        result['_meta']['mcp/www_authenticate'] = []
        self.assertFalse(check())
