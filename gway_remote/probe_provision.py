"""Trusted Watchtower console; first-time isolated probe delivery, no secrets printed."""
import argparse
import fcntl
import json
import os
import pwd
import re
import sys
import time
import uuid
from .activity_feed_provision import _child, AUTH, GATEWAY, DATABASE
from .mcp_bearer import BearerRegistry, PROBE_SCOPE, _lookup

NODE='gway-001'
ID=re.compile('[0-9a-f]{24}')


def internal(action,payload):
    account=AUTH if action in ('issue','verify','inspect','revoke') else GATEWAY
    if os.geteuid()!=pwd.getpwnam(account).pw_uid:raise PermissionError('wrong service identity')
    if action=='issue':
        if set(payload)!={'days'} or type(payload['days']) is not int or not 1<=payload['days']<=30:raise ValueError('invalid lifetime')
        if not DATABASE.is_file() or DATABASE.is_symlink():raise PermissionError('issuer unavailable')
        return BearerRegistry(DATABASE).issue_health_probe_pair(lifetime=payload['days']*86400,operator_approved=True)
    if action in ('verify','inspect','revoke'):
        if set(payload)!={'parent_id'} or not ID.fullmatch(payload['parent_id']):raise ValueError('invalid parent')
        parent=payload['parent_id'];row=_lookup(DATABASE,parent)
        if not row or row[1]!=PROBE_SCOPE:raise PermissionError('wrong credential purpose')
        if action=='revoke':BearerRegistry(DATABASE).revoke(parent);return {'revoked':True}
        if action=='inspect':return {'unrevoked':row[3] is None,'parent_expires_at':row[2]}
        return {'valid':row[3] is None and row[2]>int(time.time()),'parent_expires_at':row[2]}
    if action=='status' and not payload:op='probe_provision_status'
    elif action=='renewal-status' and not payload:op='probe_renewal_status'
    elif action=='install' and set(payload)=={'credential'}:op='probe_provision_install'
    elif action=='replace' and set(payload)=={'credential','expected_parent'} and ID.fullmatch(payload['expected_parent']):op='probe_provision_replace'
    else:raise ValueError('invalid delivery request')
    from .watchtower_exec_service import load_service
    from .watchtower_exec_transport import pinned_transport
    service=load_service();service._current_eligibility(NODE)
    transport=pinned_transport(service.relay.transport,NODE)
    if transport.node.remote_user not in ('arthe','gway-relay'):raise PermissionError('approved installation transport required')
    rid=uuid.uuid4().hex
    result=transport.invoke({'operation':op,'node':NODE,'request_id':rid,**payload})
    if result.get('node')!=NODE or result.get('request_id')!=rid or type(result.get('result')) is not dict:raise PermissionError('uncorrelated delivery')
    return result['result']


class ProvisionStageError(RuntimeError):
    def __init__(self,stage):
        self.stage=stage
        super().__init__('private provisioning stage failed')


def child(account,action,payload):
    try:return _child(account,action,payload,handler=internal)
    except Exception:raise ProvisionStageError(action if action in ('status','issue','install','verify','revoke') else 'unknown') from None


def check_receipt(receipt,*,invoke):
    if set(receipt)!={'configured','parent_id','parent_expires_at','refresh_state'} or receipt['configured'] is not True or not ID.fullmatch(receipt['parent_id']) or receipt['refresh_state']!='ready':raise PermissionError('unverified existing credential')
    verified=invoke(AUTH,'verify',{'parent_id':receipt['parent_id']})
    if verified!={'valid':True,'parent_expires_at':receipt['parent_expires_at']}:raise PermissionError('credential parent unavailable')
    return {'node':NODE,'scope':PROBE_SCOPE,'configured':True,'parent_id':receipt['parent_id'],'parent_expires_at':receipt['parent_expires_at'],'delivery':'verified','live_probe':'pending','recovery_enabled_by_command':False}


def provision(days,*,invoke=child):
    old=invoke(GATEWAY,'status',{})
    if old!={'configured':False}:return check_receipt(old,invoke=invoke)
    state=invoke(AUTH,'issue',{'days':days});parent=state['parent_id']
    if not ID.fullmatch(parent):raise RuntimeError('invalid issuer receipt')
    try:
        try:receipt=invoke(GATEWAY,'install',{'credential':state})
        except Exception:receipt=invoke(GATEWAY,'status',{})
        if receipt.get('parent_id')!=parent or receipt.get('parent_expires_at')!=state['parent_expires_at']:raise PermissionError('delivery identity mismatch')
        return check_receipt(receipt,invoke=invoke)
    except BaseException:
        invoke(AUTH,'revoke',{'parent_id':parent});raise


def inspect_renewal(*, invoke=child, now=time.time):
    '''Read-only correlation; current validity is not an issuance receipt.'''
    old = invoke(GATEWAY, 'renewal-status', {})
    if (old.get('configured') is not True
            or not ID.fullmatch(old.get('parent_id', ''))
            or old.get('refresh_state') not in ('ready','uncertain')
            or type(old.get('parent_expires_at')) is not int
            or type(old.get('pending')) is not bool):
        raise PermissionError('probe identity requires reconciliation')
    verified = invoke(AUTH, 'inspect', {'parent_id':old['parent_id']})
    matches = verified == {'unrevoked':True, 'parent_expires_at':old['parent_expires_at']}
    return {'node':NODE,'scope':PROBE_SCOPE,'parent_verified':matches,
            'parent_valid':matches and old['parent_expires_at']>int(now()),
            'refresh_state':old['refresh_state'],'pending':old['pending'],
            'previous_outcome':'unverified','replay_allowed':False}


def renew_existing(days, lead_days, *, invoke=child, now=time.time, force=False):
    """Rotate an idle known probe without revoking any uncertain identity."""
    if type(days) is not int or type(lead_days) is not int or not 1 <= lead_days < days <= 30:
        raise ValueError('invalid renewal window')
    old = invoke(GATEWAY, 'renewal-status', {})
    if old.get('pending') is not False:raise PermissionError('pending probe requires reconciliation')
    if (old.get('configured') is not True or not ID.fullmatch(old.get('parent_id', ''))
            or old.get('refresh_state') not in ('ready','uncertain') or type(old.get('parent_expires_at')) is not int):
        raise PermissionError('probe identity requires reconciliation')
    verified = invoke(AUTH, 'inspect', {'parent_id':old['parent_id']})
    if verified != {'unrevoked':True, 'parent_expires_at':old['parent_expires_at']}:
        raise PermissionError('existing probe parent unavailable')
    if not force and old['refresh_state'] == 'ready' and old['parent_expires_at'] > int(now()) + lead_days * 86400:
        return {'node':NODE, 'scope':PROBE_SCOPE, 'renewal':'not_due'}
    state = invoke(AUTH, 'issue', {'days':days})
    parent = state.get('parent_id')
    if type(parent) is not str or not ID.fullmatch(parent) or parent == old['parent_id']:
        raise RuntimeError('invalid private issuer receipt')
    # Never revoke either identity on a lost ACK. The node may have committed
    # the swap after the remote call timed out; operator reconciliation is
    # required before another issuance.
    receipt = invoke(GATEWAY, 'replace', {'credential':state, 'expected_parent':old['parent_id']})
    if receipt.get('parent_id') != parent or receipt.get('parent_expires_at') != state.get('parent_expires_at'):
        raise PermissionError('uncorrelated replacement')
    check_receipt(receipt, invoke=invoke)
    return {'node':NODE, 'scope':PROBE_SCOPE, 'renewal':'rotated',
            'live_probe':'pending', 'previous_parent':'retained'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('node',choices=[NODE]);parser.add_argument('--days',type=int,default=30)
    parser.add_argument('--inspect-renewal',action='store_true');parser.add_argument('--renew-before-days',type=int);parser.add_argument('--force',action='store_true');args=parser.parse_args(argv)
    try:
        if os.geteuid()!=0 or not sys.stdin.isatty() or not sys.stdout.isatty():raise PermissionError('interactive root console required')
        if args.inspect_renewal:
            if args.force or args.renew_before_days is not None:raise ValueError('inspection cannot renew')
            print(json.dumps(inspect_renewal(),sort_keys=True));return 0
        if not 1<=args.days<=30:raise ValueError('invalid lifetime')
        if args.renew_before_days is not None and not 1<=args.renew_before_days<args.days:raise ValueError('invalid renewal window')
        if args.force and args.renew_before_days is None:raise ValueError('force requires renewal mode')
        if input('Type gway-001 to provision the isolated health probe: ').strip()!=NODE:raise PermissionError('operator confirmation required')
        fd=os.open('/var/lib/gway-mcp-auth/probe-provision.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result = (provision(args.days) if args.renew_before_days is None else renew_existing(args.days,args.renew_before_days,force=args.force))
            print(json.dumps(result,sort_keys=True))
        finally:os.close(fd)
        return 0
    except ProvisionStageError as exc:
        print('Probe provisioning failed at stage: '+exc.stage+'. Reconcile before replacement. No recovery activation.',file=sys.stderr);return 1
    except (Exception,KeyboardInterrupt):
        print('Probe provisioning refused or uncertain; reconcile before replacement. No recovery activation.',file=sys.stderr);return 1
