#!/usr/bin/env python3
"""Authenticated external read-only MCP probe. No credentials in argv or output."""
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import sys
import tempfile
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler

URL = 'https://remote.arthexis.com/mcp'
TOKEN_FILE = Path('/etc/gway-mcp-monitor/oauth.json')
READ_BEARER_FILE = TOKEN_FILE.with_name('service-bearer.json')
READ_BEARER_PATTERN = re.compile(r'gwr_[0-9a-f]{24}_[A-Za-z0-9_-]{43}')
REFRESH_URL = 'https://remote.arthexis.com/oauth/token'


class RefreshUncertain(Exception):
    """A one-use refresh may have been consumed; never replay it."""


def _private_parent(path):
    parent = path.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o022):
        raise ValueError('unsafe credential directory')


def _read_state(path, *, probe=False):
    _private_parent(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or not 0 < info.st_size <= 16384):
            raise ValueError('unsafe credential')
        state = json.loads(stream.read(16385))
    return validate_state(state,probe=probe)


def validate_state(state, *, probe=False):
    required = {'client_id', 'access_token', 'refresh_token', 'expires_at', 'refresh_state'}
    if (type(state) is not dict or set(state) != required | {'parent_expires_at'} | ({'parent_id'} if probe else set())
            or any(type(state.get(k)) is not str or not state[k]
                   or len(state[k]) > 4096 or any(ord(c) <= 32 or ord(c) >= 127 for c in state[k])
                   for k in ('client_id', 'access_token', 'refresh_token'))
            or type(state.get('expires_at')) is not int
            or type(state.get('parent_expires_at')) is not int
            or state.get('refresh_state') not in ('ready', 'uncertain')):
        raise ValueError('invalid credential')
    if probe and (type(state['parent_id']) is not str or not re.fullmatch('[0-9a-f]{24}',state['parent_id']) or state['client_id']!='gway-health-probe-001' or not re.fullmatch(r'gwr_[0-9a-f]{24}_[A-Za-z0-9_-]{43}',state['access_token']) or not re.fullmatch(r'gwf_[0-9a-f]{24}_[A-Za-z0-9_-]{43}',state['refresh_token'])):
        raise ValueError('invalid probe credential')
    return state


def _write_state(path, state):
    _private_parent(path)
    fd, name = tempfile.mkstemp(prefix='.oauth-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(state, stream, separators=(',', ':'))
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def validate_read_bearer(state):
    if (type(state) is not dict or set(state) != {'bearer', 'expires_at'}
            or not isinstance(state['bearer'], str)
            or not READ_BEARER_PATTERN.fullmatch(state['bearer'])
            or type(state['expires_at']) is not int):
        raise ValueError('invalid service bearer')
    return state


def read_service_bearer(path):
    """The protected file opts in; unsafe or invalid files never fall back."""
    _private_parent(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 0 < info.st_size <= 1024):
            raise ValueError('unsafe service bearer')
        return validate_read_bearer(json.loads(stream.read(1025)))


def access_token(path=TOKEN_FILE, *, opener=urlopen, now=time.time, scope="gway:read", client=None):
    """Refresh with a durable, fail-closed marker before a one-use request.

    A crash or uncertain response requires explicit re-provisioning, never replay.
    """
    _private_parent(path)
    lockfd = os.open(path.parent / ('.oauth.lock' if scope=='gway:read' else '.probe-oauth.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lockfd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('unsafe lock')
        fcntl.flock(lockfd, fcntl.LOCK_EX)
        state = _read_state(path,probe=scope=='gway:health-probe')
        if scope=='gway:health-probe' and state['parent_expires_at']<=int(now()):
            raise ValueError('probe parent expired')
        if client is not None and state['client_id']!=client:
            raise ValueError('wrong observer client')
        if state['refresh_state'] != 'ready':
            raise RefreshUncertain()
        if state['expires_at'] > int(now()) + 120:
            return state['access_token']
        state['refresh_state'] = 'uncertain'
        _write_state(path, state)
        body = urlencode({'grant_type': 'refresh_token', 'client_id': state['client_id'],
                          'refresh_token': state['refresh_token'], 'resource': URL}).encode()
        request = Request(REFRESH_URL, data=body, method='POST', headers={
            'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'})
        try:
            with opener(request, timeout=15) as response:
                raw = response.read(16385)
                if response.status != 200 or len(raw) > 16384:
                    raise ValueError('refresh failed')
            result = json.loads(raw)
            if (type(result) is not dict or result.get('scope') != scope
                    or type(result.get('token_type')) is not str
                    or result['token_type'].lower() != 'bearer'
                    or type(result.get('expires_in')) is not int
                    or not 1 <= result['expires_in'] <= 3600
                    or any(type(result.get(k)) is not str or not result[k]
                           or len(result[k]) > 4096 or any(ord(c) <= 32 or ord(c) >= 127 for c in result[k])
                           for k in ('access_token', 'refresh_token'))):
                raise ValueError('invalid refresh response')
            state.update(access_token=result['access_token'], refresh_token=result['refresh_token'],
                         expires_at=int(now()) + result['expires_in'], refresh_state='ready')
            _write_state(path, state)
            return state['access_token']
        except (OSError, ValueError, TypeError, URLError):
            raise RefreshUncertain() from None
    finally:
        os.close(lockfd)


def probe(token, *, opener=urlopen):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                       'params': {'name': 'node_list', 'arguments': {}}}).encode()
    request = Request(URL, data=body, method='POST', headers={
        'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-03-26'})
    try:
        with opener(request, timeout=20) as response:
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                return 'transport_failed'
        result = json.loads(raw)
        if (not isinstance(result, dict) or result.get('id') != 1
                or not isinstance(result.get('result'), dict)
                or result['result'].get('isError') is True):
            return 'tool_failed'
        content = result['result'].get('content')
        if (not isinstance(content, list) or len(content) != 1
                or not isinstance(content[0], dict) or content[0].get('type') != 'text'
                or not isinstance(content[0].get('text'), str)):
            return 'tool_failed'
        inventory = json.loads(content[0]['text'])
        if (not isinstance(inventory, dict) or inventory.get('schema') != 1
                or not isinstance(inventory.get('nodes'), list)):
            return 'tool_failed'
        monitor = inventory.get('watchtower_monitor')
        if type(monitor) is not dict or set(monitor) != {'status'} or monitor['status'] not in ('ok', 'failed', 'unknown'):
            return 'watchtower_monitor_unavailable'
        if monitor['status'] != 'ok':
            return 'watchtower_monitor_failed' if monitor['status'] == 'failed' else 'watchtower_monitor_unavailable'
        return 'ok'
    except HTTPError as exc:
        code = exc.code
        exc.close()
        return 'authentication_failed' if code in (401, 403) else 'transport_failed'
    except (OSError, URLError, ValueError, TypeError):
        return 'transport_failed'


PROJECTION = Path('/var/lib/gway-mcp-external-health/status.json')
EXTENDED_INTERVAL = 900

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def decode_tool_result(result):
    """Gateway builtins wrap once; federated stdio providers wrap twice."""
    def unwrap(envelope):
        if not isinstance(envelope,dict) or envelope.get('isError') is True:
            raise ValueError('tool_failed')
        content=envelope.get('content')
        if not isinstance(content,list) or len(content)!=1 or not isinstance(content[0],dict) or content[0].get('type')!='text' or not isinstance(content[0].get('text'),str):
            raise ValueError('invalid_tool_envelope')
        return json.loads(content[0]['text'])
    payload=unwrap(result)
    if isinstance(payload,dict) and 'content' in payload:
        payload=unwrap(payload)
    if not isinstance(payload,(dict,list)) or isinstance(payload,dict) and ('content' in payload or 'error' in payload or payload.get('isError') is True):
        raise ValueError('invalid_tool_payload')
    return payload


def extended_probe(token, *, opener=None):
    """Fixed read-only calls; no response content or credentials in projection."""
    opener = opener or build_opener(NoRedirect()).open
    deadline=time.monotonic()+105
    def rpc(method, params, auth=True):
        headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-03-26'}
        if auth:
            headers['Authorization']='Bearer '+token
        req=Request(URL,json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode(),headers,method='POST')
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError('probe_budget')
        with opener(req,timeout=min(20,remaining)) as response:
            raw=response.read(1048577)
            if response.status!=200 or len(raw)>1048576:
                raise ValueError('response_limit')
        doc=json.loads(raw)
        if doc.get('id')!=1 or 'error' in doc or not isinstance(doc.get('result'),dict):
            raise ValueError('protocol_failure')
        return doc['result']
    def call(name,args):
        result=rpc('tools/call',{'name':name,'arguments':args})
        return decode_tool_result(result)
    report={'anonymous':'unavailable','read':'unavailable','optional_failures':0,'optional_checked':0}
    try:
        rpc('tools/list',{},False)
        report['anonymous']='unexpected_access'
    except HTTPError as exc:
        report['anonymous']='denied' if exc.code in (401,403) else 'unavailable'
        exc.close()
    except (OSError,ValueError,TypeError,AttributeError):
        pass
    stage='initialize'
    try:
        init=rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'gway-health','version':'1'}})
        if init.get('protocolVersion')!='2025-03-26':
            raise ValueError('protocol_failure')
        stage='tools_list'
        tools=rpc('tools/list',{})['tools']
        schemas={r['name']:r['inputSchema'] for r in tools}
        stage='catalog_inspect'
        rows=call('mcp_catalog_inspect',{})['tools']
        def route(name,node):
            return {'node':node} if 'node' in schemas[name].get('properties',{}) else {}
        def declared(name,node):
            return name in schemas and any(r.get('name')==name and r.get('required_scope')=='gway:read' and node in (r.get('nodes') or [r.get('node')]) for r in rows)
        stage='daily_health_status'
        name='agentops__daily_health_status'
        if not declared(name,'gway-001') or call(name,route(name,'gway-001')).get('schedule',{}).get('id')!='gway-001-daily-health':
            raise ValueError('provider_failure')
        stage='exec_preview'
        preview=call('node_exec_preview',{'node':'gway-001','command':'true'})
        if preview.get('node')!='gway-001' or preview.get('status')!='preview_only' or preview.get('authorization',{}).get('required_scope')!='gway:execute':
            raise ValueError('preview_contract_failed')
        report['read']='ok'
        stage='optional_checks'
        for name,node in [('agentops__status','gway-001'),('agentops__status','gway-004'),('gway_004_agentops__status','gway-004'),('android__status','gway-001'),('ocpp__charger_list','gway-001'),('odoo__currency_list','gway-001')]:
            if declared(name,node) and (node=='gway-001' or route(name,node) or name.startswith('gway_004_')):
                report['optional_checked']+=1
                try:
                    args=route(name,node)
                    if name=='odoo__currency_list':
                        args['limit']=1
                    payload=call(name,args)
                    if not isinstance(payload,(dict,list)) or isinstance(payload,dict) and ('error' in payload or payload.get('status')=='error'):
                        raise ValueError('optional_provider_failed')
                except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError):
                    report['optional_failures']+=1
    except HTTPError as exc:
        report['read']='authorization' if exc.code in (401,403) else 'http_failure'
        report['read_failure_stage']=stage
        if type(exc.code) is int and 100 <= exc.code <= 599:
            report['read_http_status']=exc.code
        # Retain only opaque gateway correlation IDs, never response content,
        # arbitrary headers, URLs, tokens, or exception text.
        if hasattr(exc.headers,'get_all'):
            if exc.code in (401,403):
                ids=exc.headers.get_all('X-Gway-Request-ID', [])
                field,pattern='read_request_id',r'[0-9a-f]{32}'
            elif exc.code in (502,503):
                ids=exc.headers.get_all('X-Gway-Incident-ID', [])
                field,pattern='read_incident_id',r'[0-9a-f]{24}'
            else:
                ids=[]
            if len(ids)==1 and isinstance(ids[0],str) and re.fullmatch(pattern,ids[0]):
                report[field]=ids[0]
        exc.close()
    except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError):
        report['read']='transport_or_protocol'
        report['read_failure_stage']=stage
    return report


def read_projection(path):
    try:
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o022 or info.st_size>4096:
            return None
        return json.loads(path.read_text())
    except (OSError,ValueError,TypeError):
        return None


def publish_extended(token, *, base_status="ok", path=PROJECTION, now=time.time, probe=extended_probe):
    parent=path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.geteuid() or parent.st_mode&0o022:
        raise ValueError('unsafe_projection_directory')
    previous=read_projection(path)
    stamp=int(now())
    if (base_status=='ok' and isinstance(previous,dict) and previous.get('schema')==1 and previous.get('read')=='ok' and previous.get('anonymous')=='denied'
            and type(previous.get('sample_at')) is int and 0<=stamp-previous['sample_at']<EXTENDED_INTERVAL):
        return
    if token and base_status not in ('credential_expiring','authentication_failed'):
        report=probe(token)
    else:
        report={'anonymous':'unavailable','read':'authorization','optional_checked':0,'optional_failures':0}
    data={'schema':1,'sample_at':stamp,**report}
    fd,name=tempfile.mkstemp(prefix='.status-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            os.fchmod(f.fileno(),0o644)
            json.dump(data,f,sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


PROBE_TOKEN=Path('/etc/gway-mcp-monitor/probe-oauth.json')
PROBE_STATUS=Path('/var/lib/gway-mcp-execution-health/status.json')


def execution_probe(token, *, rid, submit, opener=None, sleep=time.sleep):
    opener=opener or build_opener(NoRedirect()).open
    if not re.fullmatch("[0-9a-f]{32}",rid):raise ValueError("invalid pending nonce")
    def call(name,args):
        req=Request(URL,json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}}).encode(),{'Authorization':'Bearer '+token,'Content-Type':'application/json','Accept':'application/json','MCP-Protocol-Version':'2025-03-26'},method='POST')
        with opener(req,timeout=20) as r:
            raw=r.read(8193)
        if len(raw)>8192:raise ValueError('response_limit')
        d=json.loads(raw)
        if d.get('id')!=1 or 'error' in d:raise ValueError('invalid_rpc')
        return decode_tool_result(d['result'])
    def valid(d):
        return type(d) is dict and set(d)=={'schema','node','request_id','status','nonce_match'} and d['schema']==1 and d['node']=='gway-001' and d['request_id']==rid and type(d['nonce_match']) is bool
    def diagnostic(terminal=False):
        d=call('node_exec_diagnostic',{'request_id':rid})
        if d.get('request_id')==rid and d.get('status')=='failure' and d.get('stage') in ('ssh_transport','worker_readiness'):
            return 'exec_infra_failure',d['stage'],terminal
        if d.get('request_id')==rid and d.get('status')=='failure' and d.get('stage') in ('ssh_timeout','remote_rejected','receipt_missing','executor_busy'):
            return 'execution_unverified',d['stage'],terminal
        return 'execution_unverified',None,terminal
    try:
        if submit:
            d=call('node_exec',{'node':'gway-001','request_id':rid,'command':'printf %s '+rid,'wait_seconds':0})
            if not valid(d):return 'execution_unverified',None,False
            if d['status']=='uncertain':return diagnostic()
        for _ in range(3):
            try:
                d=call('node_result',{'request_id':rid})
            except HTTPError as e:
                if e.code!=403:raise
                e.close();return diagnostic()
            if not valid(d):return 'execution_unverified',None,False
            if d['status']=='succeeded' and d['nonce_match']:return 'ok',None,True
            if d['status'] in ('succeeded','failed','cancelled','timed_out','unknown'):return diagnostic(True)
            if d['status'] not in ('queued','running','dispatched'):return diagnostic()
            sleep(1)
        return diagnostic()
    except HTTPError as e:
        code=e.code;e.close()
        return ('authorization' if code in (401,403) else 'http_failure' if 500<=code<600 else 'execution_unverified'),None,False
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return 'transport_or_protocol',None,False


def probe_catalog(token, *, opener=None):
    opener=opener or build_opener(NoRedirect()).open
    req=Request(URL,b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',{'Authorization':'Bearer '+token,'Content-Type':'application/json','Accept':'application/json','MCP-Protocol-Version':'2025-03-26'},method='POST')
    with opener(req,timeout=15) as response:
        raw=response.read(8193)
    if len(raw)>8192:raise ValueError('probe catalog too large')
    data=json.loads(raw)
    if data.get('id')!=1 or {t['name'] for t in data['result']['tools']}!={'node_exec','node_result','node_exec_diagnostic'}:raise ValueError('probe catalog not exclusive')


def publish_execution(*, path=PROBE_STATUS, token_path=PROBE_TOKEN, now=time.time, get_token=access_token, probe=execution_probe, catalog=probe_catalog):
    _private_parent(path)
    stamp=int(now())
    previous=read_projection(path)
    if isinstance(previous,dict) and type(previous.get('sample_at')) is int and 0<=stamp-previous['sample_at']<900:
        return
    try:
        token=get_token(token_path,opener=build_opener(NoRedirect()).open,scope='gway:health-probe',client='gway-health-probe-001')
        pending=token_path.parent/'probe-pending.json'
        # The systemd unit is single-instance; also lock against manual invocation.
        fd=os.open(token_path.parent/'.probe-attempt.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:raise ValueError('unsafe probe lock')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            current=_read_state(token_path,probe=True)
            # A rotation may have occurred between access_token() and this
            # attempt lock. Never bind an old principal's request to a new
            # parent's pending receipt.
            if current['refresh_state'] != 'ready' or current['access_token'] != token:
                raise ValueError('probe credential changed during admission')
            parent=current['parent_id']
            try:
                pinfo=pending.lstat()
                if not stat.S_ISREG(pinfo.st_mode) or pinfo.st_uid!=os.geteuid() or pinfo.st_mode&0o077 or pinfo.st_size>512:raise ValueError('unsafe pending probe')
                claim=json.loads(pending.read_text())
                if set(claim)!={'parent_id','request_id'} or claim['parent_id']!=parent or not re.fullmatch('[0-9a-f]{32}',claim['request_id']):raise ValueError('pending probe requires console reconciliation')
                submit=False
            except FileNotFoundError:
                catalog(token)
                claim={'parent_id':parent,'request_id':uuid.uuid4().hex}
                _write_state(pending,claim)
                submit=True
            outcome,stage,terminal=probe(token,rid=claim['request_id'],submit=submit)
            if terminal:pending.unlink()
        finally:os.close(fd)
    except HTTPError as e:
        code=e.code;e.close()
        outcome,stage=('authorization' if code in (401,403) else 'http_failure' if 500<=code<600 else 'execution_unverified'),None
    except RefreshUncertain:
        outcome,stage='credential_unavailable',None
    except (OSError,ValueError,TypeError):
        outcome,stage='credential_unavailable',None
    # Do not assert loss of independent cloud repair routes from this node's own probe.
    data={'schema':1,'sample_at':stamp,'execute':outcome,'failure_stage':stage,'alternate_routes':'unverified'}
    fd,name=tempfile.mkstemp(prefix='.probe-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            os.fchmod(f.fileno(),0o644)
            json.dump(data,f,sort_keys=True);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


def read_bearer_has_no_execute(token, *, opener):
    # The gateway advertises all tools to support scope upgrades. The scope
    # challenge, not catalog presence, proves this bearer cannot execute.
    # This diagnostic request intentionally has no request ID or command:
    # even a wrongly scoped credential cannot dispatch work.
    body = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"node_exec_diagnostic","arguments":{}}}'
    request = Request(URL, data=body, method='POST',
                      headers={'Authorization': 'Bearer ' + token,
                               'Content-Type': 'application/json', 'Accept': 'application/json',
                               'MCP-Protocol-Version': '2025-03-26'})
    try:
        with opener(request, timeout=15) as response:
            raw = response.read(8193)
            if response.status != 200 or len(raw) > 8192:
                return False
        reply = json.loads(raw)
        result = reply['result']
        challenges = result['_meta']['mcp/www_authenticate']
        denial = {'type': 'text', 'text': 'Execution requires gway:execute authorization.'}
        expected = [denial]
        if 'gway/recovery' in result['_meta']:
            guidance = result['_meta']['gway/recovery']
            if (not isinstance(guidance, dict) or guidance != {
                    'status': 'unavailable', 'reason': 'auth_scope', 'dispatched': False,
                    'retryable': False, 'recommended_action': 'renew_authorization'}
                    or guidance['dispatched'] is not False or guidance['retryable'] is not False):
                return False
            expected.append({'type': 'text', 'text': json.dumps(
                {'gway/recovery': guidance}, separators=(',', ':'))})
        return (reply.get('id') == 1 and result.get('isError') is True
                and result.get('content') == expected
                and type(challenges) is list
                and any(type(value) is str and 'scope="gway:execute"' in value
                        for value in challenges))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def service_bearer_check(state, *, now=None, opener=None):
    now = time.time if now is None else now
    if state['expires_at'] <= int(now()):
        return 'credential_unavailable'
    opener = opener or build_opener(NoRedirect()).open
    result = probe(state['bearer'], opener=opener)
    if result == 'ok' and state['expires_at'] <= int(now()) + 7 * 86400:
        result = 'credential_expiring'
    return result


def install_read_bearer(state, path=None, *, now=time.time, opener=None, expected_id=None):
    path = READ_BEARER_FILE if path is None else path
    _private_parent(path)
    state = validate_read_bearer(state)
    if not int(now()) + 7 * 86400 < state['expires_at'] <= int(now()) + 90 * 86400:
        raise ValueError('invalid service bearer expiry')
    if expected_id is not None and (type(expected_id) is not str or not re.fullmatch('[0-9a-f]{24}',expected_id)):
        raise ValueError('invalid expected observer identity')
    fd=os.open(path.parent/'.observer-install.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077 or info.st_nlink!=1:
            raise PermissionError('unsafe observer lock')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=read_service_bearer(path)
        if expected_id is not None and (old is None or old['bearer'].split('_',2)[1]!=expected_id):
            raise PermissionError('observer identity changed')
        opener = opener or build_opener(NoRedirect()).open
        if (not read_bearer_has_no_execute(state['bearer'], opener=opener)
                or service_bearer_check(state, now=now, opener=opener) != 'ok'):
            raise ValueError('service bearer check failed')
        if expected_id is not None:
            current=read_service_bearer(path)
            if current is None or current['bearer'].split('_',2)[1]!=expected_id:
                raise PermissionError('observer identity changed')
        _write_state(path, state)
    finally:os.close(fd)


def main(extended=False):
    token=None
    try:
        state = read_service_bearer(READ_BEARER_FILE)
        if state is not None:
            result = service_bearer_check(state)
            if result == 'ok':
                token = state['bearer']
        else:
            token=access_token()
            result = probe(token)
            if result == 'ok' and _read_state(TOKEN_FILE)['parent_expires_at'] <= int(time.time()) + 7 * 86400:
                result = 'credential_expiring'
    except RefreshUncertain:
        result = 'refresh_uncertain'
    except (OSError, ValueError, UnicodeError):
        result = 'credential_unavailable'
    if extended:
        try:
            publish_extended(token,base_status=result)
        except (OSError,ValueError,TypeError):
            # A stale extended projection will be rejected by its consumer.
            pass
    print(json.dumps({'status': result}))
    return 0 if result == 'ok' else 1


def probe_install_status(path=PROBE_TOKEN):
    _private_parent(path)
    try:
        state=_read_state(path,probe=True)
    except FileNotFoundError:
        if (path.parent/'probe-pending.json').exists():raise PermissionError('pending probe needs reconciliation')
        return {'configured':False}
    return {'configured':True,'parent_id':state['parent_id'],'parent_expires_at':state['parent_expires_at'],'refresh_state':state['refresh_state']}


def install_probe_state(state, path=PROBE_TOKEN):
    _private_parent(path)
    state=validate_state(state,probe=True)
    now=int(time.time())
    if state['refresh_state']!='ready' or not now<state['expires_at']<=min(now+3600,state['parent_expires_at']) or state['parent_expires_at']>now+30*86400:
        raise ValueError('invalid probe expiry')
    fd=os.open(path.parent/'.probe-oauth.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077 or info.st_nlink!=1:raise PermissionError('unsafe lock')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if path.exists() or path.is_symlink() or (path.parent/'probe-pending.json').exists() or (path.parent/'probe-pending.json').is_symlink():
            raise PermissionError('existing identity or pending receipt requires explicit console reconciliation')
        _write_state(path,state)
        return probe_install_status(path)
    finally:os.close(fd)


def replace_probe_state(state, expected_parent, path=PROBE_TOKEN, *, now=time.time):
    """Replace only a known idle identity; never discard an uncertain receipt."""
    _private_parent(path)
    state = validate_state(state, probe=True)
    stamp = int(now())
    if (type(expected_parent) is not str or not re.fullmatch('[0-9a-f]{24}', expected_parent)
            or state['parent_id'] == expected_parent or state['refresh_state'] != 'ready'
            or not stamp < state['expires_at'] <= min(stamp + 3600, state['parent_expires_at'])
            or state['parent_expires_at'] > stamp + 30 * 86400):
        raise ValueError('invalid replacement probe')
    locks = []
    try:
        # The execution helper may already hold an access token. Hold its
        # attempt lock while checking the durable pending claim and swapping.
        for name in ('.probe-attempt.lock', '.probe-oauth.lock'):
            fd = os.open(path.parent/name, os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK, 0o600)
            locks.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                raise PermissionError('unsafe probe lock')
            fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        old = _read_state(path, probe=True)
        if old['parent_id'] != expected_parent or old['refresh_state'] not in ('ready','uncertain'):
            raise PermissionError('existing probe identity requires reconciliation')
        pending = path.parent/'probe-pending.json'
        if pending.exists() or pending.is_symlink():
            raise PermissionError('pending probe requires reconciliation')
        _write_state(path, state)
        return probe_install_status(path)
    finally:
        for fd in reversed(locks): os.close(fd)


def private_provision(action):
    import socket
    if os.geteuid()!=0 or socket.gethostname()!='gway-001':raise PermissionError('root observer required')
    if action=='--probe-provision-status':return probe_install_status()
    if action=='--probe-renewal-status':
        value=probe_install_status()
        pending=PROBE_TOKEN.parent/'probe-pending.json'
        return {**value,'pending':pending.exists() or pending.is_symlink()}
    if action=='--observer-provision-status':
        state=read_service_bearer(READ_BEARER_FILE)
        if state is None:return {'configured':False}
        return {'configured':True,'credential_id':state['bearer'].split('_',2)[1],
                'expires_at':state['expires_at']}
    if action=='--observer-provision-install':
        raw=sys.stdin.buffer.read(1025)
        if len(raw)>1024:raise ValueError('oversized credential state')
        data=json.loads(raw)
        if type(data) is not dict or set(data)!={'state','expected_id'}:raise ValueError('invalid observer replacement')
        install_read_bearer(data['state'],expected_id=data['expected_id'])
        state=read_service_bearer(READ_BEARER_FILE)
        return {'configured':True,'credential_id':state['bearer'].split('_',2)[1],
                'expires_at':state['expires_at']}
    if action=='--probe-provision-install':
        raw=sys.stdin.buffer.read(4097)
        if len(raw)>4096:raise ValueError('oversized credential state')
        return install_probe_state(json.loads(raw))
    if action=='--probe-provision-replace':
        raw=sys.stdin.buffer.read(4097)
        if len(raw)>4096:raise ValueError('oversized credential state')
        data=json.loads(raw)
        if type(data) is not dict or set(data)!={'credential','expected_parent'}:
            raise ValueError('invalid replacement request')
        return replace_probe_state(data['credential'],data['expected_parent'])
    raise ValueError('invalid private operation')


def install_probe_console(path=PROBE_TOKEN):
    import getpass
    import socket
    if os.geteuid()!=0 or socket.gethostname()!='gway-001' or not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PermissionError('trusted node console required')
    state=validate_state(json.loads(getpass.getpass('Paste dedicated probe credential JSON (hidden): ')),probe=True)
    if input('Type gway-001 to install this isolated probe identity: ')!='gway-001':raise PermissionError('installation cancelled')
    install_probe_state(state,path)
    print('Dedicated probe credential installed; no existing grant modified.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--install-read-bearer']:
        try:
            if os.geteuid() != 0 or sys.stdin.isatty():
                raise PermissionError('root and protected stdin required')
            raw = sys.stdin.buffer.read(1025)
            if len(raw) > 1024:
                raise ValueError('oversized service bearer state')
            install_read_bearer(json.loads(raw))
        except (OSError, ValueError, TypeError, UnicodeError):
            print('Read-only service bearer installation refused', file=sys.stderr)
            sys.exit(1)
        print('Read-only service bearer installed')
        sys.exit(0)
    if len(sys.argv)==2 and sys.argv[1] in ('--probe-provision-status','--probe-renewal-status','--probe-provision-install','--probe-provision-replace','--observer-provision-status','--observer-provision-install'):
        try:print(json.dumps(private_provision(sys.argv[1]),sort_keys=True))
        except (OSError,ValueError,TypeError,PermissionError,KeyError):sys.exit(1)
        sys.exit(0)
    if sys.argv[1:]==["--install-probe"]:
        try:install_probe_console()
        except (OSError,ValueError,TypeError,PermissionError):
            print('Probe credential installation refused',file=sys.stderr);sys.exit(1)
        sys.exit(0)
    if sys.argv[1:]==["--execution"]:
        try:publish_execution()
        except (OSError,ValueError,TypeError):sys.exit(1)
        sys.exit(0)
    sys.exit(main(extended=sys.argv[1:]==["--extended"]))
