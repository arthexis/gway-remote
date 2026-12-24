#!/usr/bin/env python3
"""Renew a scoped Watchtower bearer and email it before the active parent expires."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import runpy
import select
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid

HOME = Path.home()
STATE_DIR = HOME / '.local/state/gway-bearer-renewal'
STATE = STATE_DIR / 'state.json'
INITIAL = HOME / 'gway-mcp-execute-bearer.txt'
NOTIFIER = str(HOME / '.local/bin/gway-system-notify')
RECIPIENT = None
OPERATOR_MODE = False
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10', 'watchtower']
CONFIG = HOME / '.config/gway-remote/bearer-renewal.toml'
TOKEN = re.compile(rb'\bgwr_[0-9a-f]{24}_[A-Za-z0-9_-]+\b')
LEAD = 3 * 86400

REMOTE_STATUS = '''import sys,sqlite3,json,time
k=sys.stdin.read().strip()
if len(k)!=24 or any(x not in "0123456789abcdef" for x in k): raise SystemExit(1)
c=sqlite3.connect("file:/var/lib/gway-mcp-auth/credentials.sqlite3?mode=ro",uri=True)
p=c.execute("select scope,expires_at,revoked_at from credentials where key_id=?",(k,)).fetchone()
if p is None: print(json.dumps({"found":False})); raise SystemExit()
n=int(time.time())
f=c.execute("select count(*) from delegations d join credentials x on x.key_id=d.key_id join oauth_refresh r on r.family_id=x.key_id where d.parent_id=? and x.revoked_at is null and x.expires_at>? and r.consumed_at is null and r.expires_at>?",(k,n,n)).fetchone()[0]
unified=bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operator_identity'").fetchone() and c.execute("SELECT 1 FROM operator_identity WHERE singleton=1").fetchone())
op=None
if unified:
    row=c.execute("SELECT o.principal FROM operator_credentials o JOIN operator_identity i ON i.principal=o.principal WHERE o.key_id=? AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=o.key_id)",(k,)).fetchone()
    if row: op=row[0]
print(json.dumps({"found":True,"scope":p[0],"expires_at":p[1],"active":p[2] is None and p[1]>n,"linked":f>0,"unified_operator":unified,"operator_principal":op}))'''


def configure(path=CONFIG):
    """Read operator-owned policy; credentials remain in their existing files."""
    global RECIPIENT, LEAD, OPERATOR_MODE
    OPERATOR_MODE = False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 16384):
            raise PermissionError('unsafe renewal configuration')
        doc = tomllib.loads(stream.read(16385).decode('utf-8'))
    if not doc or not set(doc) <= {'execute', 'feed', 'probe', 'observer', 'lcd'}:
        raise ValueError('invalid renewal configuration')
    config = doc.get('execute')
    if config is not None:
        if (type(config) is not dict or not {'recipient', 'lead_days'} <= set(config)
                or not set(config) <= {'recipient', 'lead_days', 'operator'}
                or type(config.get('operator', False)) is not bool):
            raise ValueError('invalid execute renewal policy')
        OPERATOR_MODE = config.get('operator', False)
        recipient, days = config['recipient'], config['lead_days']
        if (not isinstance(recipient, str) or not re.fullmatch(r'[^\s@]+@[^\s@]+', recipient)
                or type(days) is not int or not 1 <= days <= 29):
            raise ValueError('invalid execute renewal policy')
        RECIPIENT, LEAD = recipient.casefold(), days * 86400
    from .bearer_renewal_feed import validate, validate_probe
    feeds = doc.get('feed', [])
    if type(feeds) is not list:
        raise ValueError('invalid feed renewal configuration')
    for entry in feeds:
        validate(entry)
    if len({entry['node'] for entry in feeds}) != len(feeds):
        raise ValueError('duplicate feed producer')
    probe = doc.get('probe')
    if probe is not None: validate_probe(probe)
    observer = doc.get('observer')
    if observer is not None:
        from .bearer_renewal_observer import validate as validate_observer
        validate_observer(observer)
    lcd = doc.get('lcd', [])
    if type(lcd) is not list:
        raise ValueError('invalid LCD renewal configuration')
    from .bearer_renewal_lcd import validate as validate_lcd
    for entry in lcd: validate_lcd(entry)
    if len({entry['origin'] for entry in lcd}) != len(lcd):
        raise ValueError('duplicate LCD source')
    return config is not None, feeds, probe, observer, lcd


def atomic_bytes(path, content):
    fd, tmp = tempfile.mkstemp(prefix='.write-', dir=STATE_DIR)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(content); out.flush(); os.fsync(out.fileno())
        os.replace(tmp, path)
        d = os.open(STATE_DIR, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(d)
        finally: os.close(d)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def save(state):
    atomic_bytes(STATE, (json.dumps(state, sort_keys=True) + '\n').encode())


def read_token(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
            raise RuntimeError('credential file permissions are unsafe')
        data = os.read(fd, 512).strip()
    finally: os.close(fd)
    if not TOKEN.fullmatch(data): raise RuntimeError('credential file format is invalid')
    return data


def remote_status(token):
    key = token.decode().split('_', 2)[1]
    result = subprocess.run(SSH + ['sudo', '-n', 'python3', '-c', shlex.quote(REMOTE_STATUS)],
                            input=key+'\n', text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=20, check=True)
    return json.loads(result.stdout)


def issue(scope="gway:execute", days=30):
    master, slave = pty.openpty()
    args = ['--scope', scope] if scope is not None else []
    proc = subprocess.Popen(SSH[:-1] + ['-tt', SSH[-1], 'sudo', '-n', 'gway-remote', 'bearer', 'issue', *args, '--days', str(days)],
                            stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave); data = b''
    try:
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 1)
            if ready:
                try: chunk = os.read(master, 4096)
                except OSError as e:
                    if e.errno == errno.EIO: break
                    raise
                if not chunk: break
                data += chunk
                if len(data) > 16384: raise RuntimeError('unexpected issuance output')
            elif proc.poll() is not None: break
        try: rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait(); raise RuntimeError('issuance timed out')
        matches = TOKEN.findall(data)
        if rc != 0 or len(matches) != 1: raise RuntimeError('issuance outcome uncertain')
        return matches[0]
    finally:
        if proc.poll() is None: proc.kill(); proc.wait()
        os.close(master)


def mail_context():
    mail = runpy.run_path(NOTIFIER)
    values = mail['load_runtime_env']()
    if mail['choose_recipient'](values, 'primary').casefold() != RECIPIENT:
        raise RuntimeError('notification recipient does not match requested address')
    if not (values.get('EMAIL_USE_SSL', '').lower() == 'true' or values.get('EMAIL_USE_TLS', '').lower() == 'true'):
        raise RuntimeError('notification transport is not encrypted')
    for key in ('DEFAULT_FROM_EMAIL', 'EMAIL_HOST', 'EMAIL_PORT', 'EMAIL_HOST_USER', 'EMAIL_HOST_PASSWORD'):
        mail['require'](values, key)
    return mail, values


def send(token, expires):
    mail, values = mail_context()
    date = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(expires))
    kind = 'operator' if OPERATOR_MODE else 'execute-only'
    guidance = ('Enter the operator bearer and select Connect. ' if OPERATOR_MODE else
                'Choose execute explicitly. This bearer does not grant read access. ')
    body = ('Your new GWay Remote '+kind+' bearer expires '+date+'.\n\n'
            'Reconnect GWay Remote in ChatGPT and enter the bearer below on the GWay consent page. '
            + guidance + 'The existing connection does not automatically switch to this bearer.\n\n'
            + token.decode() + '\n')
    mail['send_message'](values, channel='primary', subject='GWay Remote bearer renewal', body=body, attachments=[])


def validate_renewal_parent(status):
    """Do not let an old execute policy or credential bootstrap full authority."""
    if OPERATOR_MODE:
        from .mcp_bearer import COMBINED_SCOPE, OPERATOR_SCOPE
        if (status.get('active') is not True
                or status.get('scope') not in (OPERATOR_SCOPE, COMBINED_SCOPE)
                or status.get('unified_operator') is not True
                or not re.fullmatch(r'[0-9a-f]{24}', status.get('operator_principal') or '')):
            raise RuntimeError('operator renewal requires an existing valid operator credential')
        return status['operator_principal']
    if status.get('unified_operator'):
        raise RuntimeError('legacy execute renewal retired; explicit operator policy required')
    if not status.get('active') or status.get('scope') != 'gway:execute':
        raise RuntimeError('legacy execute parent is invalid or expired')
    return None


def main(*, force=False):
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    lockfd = os.open(STATE_DIR/'lock', os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW, 0o600)
    with os.fdopen(lockfd, 'a') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError('unsafe execute renewal lock')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fd = os.open(STATE, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            state = {'phase':'current', 'current':str(INITIAL)}
        else:
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096:
                    raise PermissionError('unsafe execute renewal state')
                state = json.load(stream)
        if state['phase'] in ('issuing', 'sending', 'blocked'):
            raise RuntimeError('manual reconciliation required; no automatic retry')
        if state['phase'] == 'waiting':
            pending = read_token(Path(state['pending']))
            status = remote_status(pending)
            principal = validate_renewal_parent(status)
            if OPERATOR_MODE and state.get('operator_principal') != principal:
                raise RuntimeError('replacement operator identity differs; reconcile existing state')
            if not status.get('linked'):
                print('replacement emailed; awaiting operator reconnect'); return
            state = {'phase':'current', 'current':state['pending']}; save(state)
        if state['phase'] != 'current': raise RuntimeError('unknown schedule state')
        current = read_token(Path(state['current']))
        status = remote_status(current)
        principal = validate_renewal_parent(status)
        if not force and status['expires_at'] - int(time.time()) > LEAD:
            print('current bearer is not yet due for renewal'); return
        mail_context()
        state['phase']='issuing'; save(state)
        new = issue(scope=None) if OPERATOR_MODE else issue()
        pending_path = STATE_DIR/('bearer-'+uuid.uuid4().hex)
        atomic_bytes(pending_path, new+b'\n')
        state.update(phase='sending', pending=str(pending_path))
        if OPERATOR_MODE:
            state['operator_principal'] = principal
        save(state)
        new_status = remote_status(new)
        if validate_renewal_parent(new_status) != principal:
            raise RuntimeError('new bearer operator identity differs')
        send(new, new_status['expires_at'])
        state['phase']='waiting'; save(state)
        print('replacement submitted to mail server; awaiting operator reconnect')


def _reachable():
    """Retry only the side-effect-free preflight, within its original 20 s budget."""
    deadline = time.monotonic() + 20
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            rc = subprocess.run(SSH + ['true'], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=min(12, remaining)).returncode
        except subprocess.TimeoutExpired:
            rc = 255
        except subprocess.SubprocessError:
            return False
        if rc != 255:
            return rc == 0
        if not attempt:
            time.sleep(0.25)
    return False


def cli(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Check configured GWAY bearer renewal policies')
    parser.add_argument('action', choices=('run','validate','status','reconcile'))
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--identity', help='Configured identity (execute, observer, probe, feed:NODE, or lcd:ORIGIN)')
    parser.add_argument('--force', action='store_true', help='Renew the selected identity before its normal window')
    args = parser.parse_args(argv)
    try:
        execute, feeds, probe, observer, lcd = configure(args.config)
        if args.force and (args.action != 'run' or not args.identity):
            raise ValueError('force requires one selected identity')
        configured = ({'execute'} if execute else set()) | ({'probe'} if probe is not None else set()) | ({'observer'} if observer is not None else set()) | {'feed:'+x['node'] for x in feeds} | {'lcd:'+x['origin'] for x in lcd}
        if args.identity and args.identity not in configured:
            raise ValueError('identity is not configured')
        if args.action == 'status' and args.identity != 'probe':
            from .bearer_renewal_status import status
            names = [args.identity] if args.identity else sorted(configured)
            print(json.dumps({name: status(name, sys.modules[__name__]) for name in names},
                             sort_keys=True))
            return 0
        if args.action in ('status', 'reconcile'):
            if args.identity != 'probe': raise ValueError('select --identity probe')
            from .bearer_renewal_probe_diagnostics import evidence, reconcile
            if args.action == 'status':
                print(json.dumps(evidence(STATE_DIR), sort_keys=True)); return 0
            report, changed = reconcile(STATE_DIR)
            print(json.dumps({'evidence': report, 'reconciled': changed}, sort_keys=True))
            return 0 if changed else 1
        if args.action == 'validate':
            print('renewal policy valid; identities=' + str(int(execute) + len(feeds) + int(probe is not None) + int(observer is not None) + len(lcd)))
            return 0
        present = subprocess.run(['/usr/local/libexec/bastion-key-present', '--status'],
                                 capture_output=True, text=True, timeout=20)
        if present.returncode == 1 and present.stdout.strip() == 'absent':
            print('Bastion unavailable; renewal deferred')
            return 0
        if present.returncode != 0 or present.stdout.strip() != 'present':
            raise RuntimeError('Bastion status unavailable')
        if not _reachable():
            print('Watchtower unavailable; renewal deferred')
            return 0
        STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = STATE_DIR.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError('unsafe renewal state directory')
        from .bearer_renewal_feed import ProbeRenewalFailure, RenewalUncertain, run
        outcomes = []
        def run_one(name, fn):
            try:
                result = fn()
                print(name + ': ' + result)
                outcomes.append(result != 'bastion_unavailable')
            except Exception as exc:
                if isinstance(exc, RenewalUncertain):
                    hint = ('inspect status and reconcile' if name == 'probe' else 'review the prior operation')
                    print(name + ': previous renewal is uncertain; ' + hint + ' before retrying', file=sys.stderr)
                elif name == 'probe':
                    reason = exc.reason if isinstance(exc, ProbeRenewalFailure) else 'unexpected_error'
                    print(f'probe: renewal failed ({reason}); inspect status before retrying', file=sys.stderr)
                else:
                    print(name + ': blocked (' + type(exc).__name__ + ')', file=sys.stderr)
                outcomes.append(False)
        if execute and (not args.identity or args.identity == 'execute'):
            def execute_check():
                main(force=args.force)
                return 'checked'
            run_one('execute', execute_check)
        if observer is not None and (not args.identity or args.identity == 'observer'):
            from .bearer_renewal_observer import run as run_observer
            run_one('observer', lambda: run_observer(observer, STATE_DIR, bastion=lambda:True, force=args.force))
        if probe is not None and (not args.identity or args.identity == 'probe'):
            run_one('probe', lambda: run(probe, STATE_DIR, probe=True, bastion=lambda:True, force=args.force))
        for entry in feeds:
            if not args.identity or args.identity == 'feed:'+entry['node']:
                run_one('feed ' + entry['node'], lambda entry=entry: run(entry, STATE_DIR, bastion=lambda:True, force=args.force))
        if lcd:
            from .bearer_renewal_lcd import run as run_lcd
            for entry in lcd:
                if not args.identity or args.identity == 'lcd:'+entry['origin']:
                    run_one('lcd ' + entry['origin'], lambda entry=entry: run_lcd(entry, STATE_DIR, bastion=lambda:True, force=args.force))
        return 0 if outcomes and all(outcomes) else 1
    except Exception as exc:
        print('bearer renewal blocked: ' + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(cli())
