"""Trusted Watchtower console preparation for an exact LCD/Sound source."""
import argparse
import copy
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import sys
import tempfile
import time

from .activity_feed_provision import AUTH, DATABASE, _child
from .lcd_sound_grant_store import POLICY_PATH, load_operator_grants
from .lcd_sound_source_policy import authorize
from .mcp_bearer import BearerRegistry

ID = re.compile(r'[0-9a-f]{24}\Z')
ORIGINS = frozenset(('ocpp-abb-1','gelectriic.com'))


def private(action, payload):
    if os.geteuid() != pwd.getpwnam(AUTH).pw_uid: raise PermissionError('wrong issuer account')
    if action == 'inspect':
        key = payload['key']
        if not ID.fullmatch(key): raise ValueError('invalid identity')
        with sqlite3.connect('file:' + str(DATABASE) + '?mode=ro',uri=True) as db:
            seen=set(); expires=None
            while True:
                if key in seen or len(seen)>=32: raise PermissionError('invalid credential ancestry')
                seen.add(key)
                row=db.execute('select scope,expires_at,revoked_at from credentials where key_id=?',(key,)).fetchone()
                if not row or row[0] != 'gway:lcd-sound' or row[2] is not None: raise PermissionError('source identity unavailable')
                expires=row[1] if expires is None else min(expires,row[1])
                parent=db.execute('select parent_id from delegations where key_id=?',(key,)).fetchone()
                if not parent: return {'principal':key,'expires_at':expires}
                key=parent[0]
    if action == 'issue':
        if type(payload.get('days')) is not int or not 1 <= payload['days'] <= 90: raise ValueError('invalid lifetime')
        return {'credential':BearerRegistry(DATABASE).issue(scope='gway:lcd-sound',lifetime=payload['days']*86400,operator_approved=True)}
    raise ValueError('invalid issuer operation')


def issuer(action,payload):
    return _child(AUTH,action,payload,handler=private)


def read_grants():
    return load_operator_grants(reject_duplicates=True)


def save(grants, path=POLICY_PATH):
    path=Path(path)
    # The loader validates the existing root-owned directory and file first.
    load_operator_grants(path, reject_duplicates=True)
    metadata=path.lstat()
    fd,tmp=tempfile.mkstemp(prefix='.lcd-sources-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as out:
            os.fchmod(out.fileno(),stat.S_IMODE(metadata.st_mode))
            os.fchown(out.fileno(),metadata.st_uid,metadata.st_gid)
            json.dump({'schema':1,'grants':grants},out,sort_keys=True)
            out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def prepare(origin, current_id, days, lead_days, *, invoke=issuer, read=read_grants, write=save, now=time.time, force=False):
    if (origin not in ORIGINS or not ID.fullmatch(current_id) or type(days) is not int
            or type(lead_days) is not int or not 1 <= lead_days < days <= 90):
        raise ValueError('invalid renewal policy')
    status=invoke('inspect',{'key':current_id})
    principal=status.get('principal');expiry=status.get('expires_at')
    if type(principal) is not str or not ID.fullmatch(principal) or type(expiry) is not int:
        raise PermissionError('source identity requires reconciliation')
    grants=read();grant=grants.get(principal)
    # Prove the current exact grant accepts a status operation without hardware effects.
    stamp=datetime.now(timezone.utc)
    event={'schema':1,'node':'gway-001','origin':origin,'request_id':'0'*32,
           'expires_at':(stamp+timedelta(seconds=20)).isoformat(),'device':'lcd',
           'action':'status','arguments':{},'hops':0}
    authorize(event,verified_principal=principal,grants=grants)
    if not force and expiry>int(now())+lead_days*86400: return {'origin':origin,'renewal':'not_due'}
    if len(grants) >= 64: raise PermissionError('source grant capacity exhausted')
    issued=invoke('issue',{'days':days});token=issued.get('credential')
    match=re.fullmatch(r'gwr_([0-9a-f]{24})_[A-Za-z0-9_-]{43}',token or '')
    if not match or match[1] in grants: raise PermissionError('invalid candidate identity')
    new=copy.deepcopy(grants);new[match[1]]=copy.deepcopy(grant)
    # Keep the old source and grant until new delivery is independently proven.
    write(new)
    return {'origin':origin,'renewal':'prepared','credential':token,'previous_id':current_id}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('origin',choices=sorted(ORIGINS));p.add_argument('current_id')
    p.add_argument('--days',type=int,default=30);p.add_argument('--renew-before-days',type=int,default=5)
    p.add_argument('--force',action='store_true')
    args=p.parse_args(argv)
    try:
        if os.geteuid()!=0 or not sys.stdin.isatty() or not sys.stdout.isatty():raise PermissionError('trusted console required')
        if input('Type the source name to confirm LCD renewal: ').strip()!=args.origin:raise PermissionError('confirmation mismatch')
        fd=os.open('/var/lib/gway-mcp-auth/lcd-renewal.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:raise PermissionError('unsafe lock')
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result=prepare(args.origin,args.current_id,args.days,args.renew_before_days,force=args.force)
            print(json.dumps(result,sort_keys=True))
        finally:os.close(fd)
        return 0
    except Exception:
        print('LCD source renewal requires reconciliation',file=sys.stderr);return 1
