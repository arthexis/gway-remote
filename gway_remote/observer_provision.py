"""Trusted Watchtower console rotation of gway-001's read-only observer."""
import argparse
import fcntl
import json
import os
import pwd
import re
import stat
import sys
import time
import uuid
from .activity_feed_provision import _child, AUTH, GATEWAY, DATABASE
from .mcp_bearer import BearerRegistry

NODE='gway-001'
TOKEN=re.compile(r'gwr_([0-9a-f]{24})_[A-Za-z0-9_-]{43}\Z')


def private(action,payload):
    if action=='issue':
        if os.geteuid()!=pwd.getpwnam(AUTH).pw_uid:raise PermissionError('wrong issuer')
        days=payload.get('days')
        if set(payload)!={'days'} or type(days) is not int or not 8<=days<=89:raise ValueError('invalid lifetime')
        token=BearerRegistry(DATABASE).issue_observer(lifetime=days*86400, operator_approved=True)
        return {'bearer':token,'expires_at':int(time.time())+(days-1)*86400}
    if os.geteuid()!=pwd.getpwnam(GATEWAY).pw_uid:raise PermissionError('wrong relay')
    if action=='status' and not payload:operation='observer_provision_status'
    elif action=='install' and set(payload)=={'credential'}:operation='observer_provision_install'
    else:raise ValueError('invalid observer operation')
    from .watchtower_exec_service import load_service
    from .watchtower_exec_transport import pinned_transport
    service=load_service();service._current_eligibility(NODE)
    transport=pinned_transport(service.relay.transport,NODE)
    if transport.node.remote_user not in ('arthe','gway-relay'):raise PermissionError('unapproved relay')
    rid=uuid.uuid4().hex
    response=transport.invoke({'operation':operation,'node':NODE,'request_id':rid,**payload})
    if response.get('node')!=NODE or response.get('request_id')!=rid or type(response.get('result')) is not dict:
        raise PermissionError('uncorrelated observer delivery')
    return response['result']


def child(account,action,payload):
    try:return _child(account,action,payload,handler=private,timeout=90 if action=='install' else 25)
    except Exception:raise RuntimeError('observer provisioning unavailable') from None


def renew(days,lead_days,*,invoke=child,now=time.time,force=False):
    if type(days) is not int or type(lead_days) is not int or not 7<lead_days<days<=89:
        raise ValueError('invalid observer renewal policy')
    old=invoke(GATEWAY,'status',{})
    if (old.get('configured') is not True or type(old.get('credential_id')) is not str
            or not re.fullmatch('[0-9a-f]{24}',old['credential_id']) or type(old.get('expires_at')) is not int):
        raise PermissionError('observer identity unavailable')
    if not force and old['expires_at']>int(now())+lead_days*86400:
        return {'node':NODE,'scope':'gway:read','renewal':'not_due'}
    state=invoke(AUTH,'issue',{'days':days})
    match=TOKEN.fullmatch(state.get('bearer',''))
    if not match or type(state.get('expires_at')) is not int:raise PermissionError('invalid new identity')
    # On a lost ACK retain both credentials and require coordinator reconciliation.
    receipt=invoke(GATEWAY,'install',{'credential':{'state':state,'expected_id':old['credential_id']}})
    if receipt!={'configured':True,'credential_id':match[1],'expires_at':state['expires_at']}:
        raise PermissionError('uncorrelated observer delivery')
    return {'node':NODE,'scope':'gway:read','renewal':'rotated','previous_credential':'retained'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('node',choices=[NODE]);parser.add_argument('--days',type=int,default=30)
    parser.add_argument('--renew-before-days',type=int,default=10);parser.add_argument('--force',action='store_true');args=parser.parse_args(argv)
    try:
        if os.geteuid()!=0 or not sys.stdin.isatty() or not sys.stdout.isatty():raise PermissionError('trusted console required')
        if input('Type gway-001 to renew the read-only observer: ').strip()!=NODE:raise PermissionError('confirmation mismatch')
        fd=os.open('/var/lib/gway-mcp-auth/observer-provision.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o077:raise PermissionError('unsafe lock')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            print(json.dumps(renew(args.days,args.renew_before_days,force=args.force),sort_keys=True))
        finally:os.close(fd)
        return 0
    except Exception:
        print('Observer renewal requires reconciliation',file=sys.stderr);return 1
