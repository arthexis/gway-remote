"""Fixed per-user LCD/Sound source credential verification and replacement."""
import json
import fcntl
import os
from pathlib import Path
import re
import stat
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
import uuid

URL = 'https://remote.arthexis.com/v1/lcd-sound/event'
TOKEN = re.compile(r'gwr_([0-9a-f]{24})_[A-Za-z0-9_-]{43}\Z')
ORIGINS = frozenset(('ocpp-abb-1','gelectriic.com'))


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or info.st_size > 4096):
            raise PermissionError('unsafe source file')
        return stream.read(4097)


def source(origin, *, home=None):
    if origin not in ORIGINS: raise ValueError('invalid source')
    root = (Path.home() if home is None else Path(home)) / '.config/gway-lcd-sound'
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe source directory')
    cfg = json.loads(read_private(root/'server-source.json'))
    expected = {'schema':1, 'origin':origin, 'url':URL, 'token_file':str(root/'server-source.token')}
    if cfg != expected: raise PermissionError('source binding changed')
    raw = read_private(root/'server-source.token').decode('ascii').strip()
    match = TOKEN.fullmatch(raw)
    if not match: raise PermissionError('invalid current source identity')
    return root, match.group(1)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None


def verify(origin, token, *, opener=None, now=None):
    now = now or datetime.now(timezone.utc)
    rid = uuid.uuid4().hex
    body = {'schema':1,'node':'gway-001','origin':origin,'request_id':rid,
            'expires_at':(now+timedelta(seconds=20)).isoformat(),'device':'lcd',
            'action':'status','arguments':{},'hops':0}
    request = urllib.request.Request(URL, json.dumps(body).encode(),
        {'Authorization':'Bearer '+token,'Content-Type':'application/json'}, method='POST')
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open
    with opener(request, timeout=16) as response:
        if response.status != 200: raise PermissionError('source verification failed')
        raw = response.read(8193)
    if len(raw)>8192: raise ValueError('oversized source receipt')
    value = json.loads(raw)
    if (type(value) is not dict or value.get('source') != origin or value.get('node') != 'gway-001'
            or value.get('request_id') != rid or value.get('status') != 'succeeded'):
        raise PermissionError('uncorrelated source receipt')


def install(origin, expected_id, credential, *, home=None, verifier=verify):
    if not re.fullmatch(r'[0-9a-f]{24}', expected_id): raise ValueError('invalid current identity')
    match = TOKEN.fullmatch(credential) if type(credential) is str else None
    if not match or match.group(1)==expected_id: raise ValueError('invalid replacement')
    root, _ = source(origin, home=home)
    lockfd = os.open(root/'server-source-renewal.lock', os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lockfd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError('unsafe source lock')
        fcntl.flock(lockfd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        if source(origin, home=home)[1] != expected_id: raise PermissionError('source identity changed')
        verifier(origin, credential)
        if source(origin, home=home)[1] != expected_id: raise PermissionError('source identity changed')
        fd, tmp = tempfile.mkstemp(prefix='.lcd-source-', dir=root)
        try:
            with os.fdopen(fd,'wb') as out:
                os.fchmod(out.fileno(),0o600); out.write((credential+'\n').encode()); out.flush(); os.fsync(out.fileno())
            os.replace(tmp,root/'server-source.token')
            directory=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(directory)
            finally: os.close(directory)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    finally:
        os.close(lockfd)
    return {'origin':origin,'credential_id':match.group(1),'delivered':True}


def main():
    import sys
    try:
        raw=sys.stdin.buffer.read(8193)
        if len(raw)>8192: raise ValueError('request too large')
        req=json.loads(raw)
        if type(req) is not dict or req.get('operation') not in ('status','install'): raise ValueError('invalid request')
        if req['operation']=='status' and set(req)=={'operation','origin'}:
            _, current=source(req['origin']); result={'origin':req['origin'],'credential_id':current}
        elif req['operation']=='install' and set(req)=={'operation','origin','expected_id','credential'}:
            result=install(req['origin'],req['expected_id'],req['credential'])
        else: raise ValueError('invalid request fields')
        print(json.dumps(result,sort_keys=True))
        return 0
    except Exception:
        print('LCD source renewal unavailable',file=sys.stderr)
        return 1

if __name__=='__main__':
    raise SystemExit(main())
