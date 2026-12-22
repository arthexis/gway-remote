"""Bounded, durable invocation of the existing Watchtower feed provisioner."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import stat
import subprocess
import tempfile
import time

NODE = re.compile(r'(?:gway-[0-9]{3,}|ocpp-abb-1)\Z')
REPO = re.compile(r'arthexis/[A-Za-z0-9_.-]{1,100}\Z')


def validate(entry):
    if type(entry) is not dict or set(entry) != {'node', 'repositories', 'notifications', 'days', 'lead_days'}:
        raise ValueError('invalid feed renewal policy')
    node, repos = entry['node'], entry['repositories']
    if not isinstance(node, str) or not NODE.fullmatch(node) or type(repos) is not list:
        raise ValueError('invalid producer')
    if any(not isinstance(x, str) or not REPO.fullmatch(x) for x in repos) or len(repos) != len(set(repos)):
        raise ValueError('invalid repository list')
    if type(entry['notifications']) is not bool or type(entry['days']) is not int or type(entry['lead_days']) is not int:
        raise ValueError('invalid feed renewal policy')
    if not 1 <= entry['lead_days'] < entry['days'] <= 30:
        raise ValueError('invalid renewal window')
    if (node == 'ocpp-abb-1' and (repos or not entry['notifications'])) or (node != 'ocpp-abb-1' and not 1 <= len(repos) <= 32):
        raise ValueError('invalid producer policy')
    return entry


def atomic(path, data):
    fd, name = tempfile.mkstemp(prefix='.feed-renew-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(data, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(name): os.unlink(name)


PROBE_FAILURE_REASONS = (
    'timeout', 'ssh_nonzero_exit', 'confirmation_prompt_missing',
    'console_output_limit', 'unverified_receipt', 'unexpected_error',
)


class ProbeRenewalFailure(RuntimeError):
    def __init__(self, reason):
        self.reason = reason if reason in PROBE_FAILURE_REASONS else 'unexpected_error'
        super().__init__(self.reason)


def invoke(entry, *, probe=False, observer=False, force=False):
    """PTY is required by the existing root console; never return raw output."""
    def failure(reason, message='renewal result uncertain'):
        return ProbeRenewalFailure(reason) if probe else RuntimeError(message)

    args = ['ssh', '-tt', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=10', 'watchtower', 'sudo', '-n', 'gway-remote']
    if observer:
        args += ['observer-renew', entry['node'], '--days', str(entry['days']),
                 '--renew-before-days', str(entry['lead_days'])]
    elif probe:
        args += ['probe-provision', entry['node'], '--days', str(entry['days']),
                 '--renew-before-days', str(entry['lead_days'])]
    else:
        args += ['feed-provision', entry['node'], '--days', str(entry['days']),
                 '--renew-before-days', str(entry['lead_days'])]
        for repo in entry['repositories']: args.extend(['--repository', repo])
        if entry['notifications']: args.append('--notifications')
    if force: args.append('--force')
    master, slave = pty.openpty()
    proc = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave)
    output, confirmed = b'', False
    try:
        deadline = time.monotonic() + (150 if observer else 90)
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 1)
            if ready:
                try: chunk = os.read(master, 4096)
                except OSError as exc:
                    if exc.errno == errno.EIO: break
                    raise
                if not chunk: break
                output += chunk
                if len(output) > 16384: raise failure('console_output_limit', 'unbounded console output')
                if not confirmed and (b'Type the node name to confirm:' in output or b'Type gway-001 to provision the isolated health probe:' in output or b'Type gway-001 to renew the read-only observer:' in output):
                    os.write(master, (entry['node'] + '\n').encode('ascii'))
                    confirmed = True
            elif proc.poll() is not None: break
        try: rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise failure('timeout') from None
        if rc != 0:
            raise failure('ssh_nonzero_exit')
        if not confirmed:
            raise failure('confirmation_prompt_missing')
        records = []
        for line in output.decode('utf-8', 'replace').splitlines():
            try: value = json.loads(line)
            except ValueError: continue
            if isinstance(value, dict): records.append(value)
        if len(records) != 1 or records[0].get('node') != entry['node'] or records[0].get('scope') != ('gway:read' if observer else 'gway:health-probe' if probe else 'gway:feed-publish') or records[0].get('renewal') not in ('not_due', 'rotated'):
            raise failure('unverified_receipt', 'unverified renewal receipt')
        return records[0]['renewal']
    finally:
        if proc.poll() is None: proc.kill(); proc.wait()
        os.close(master)


def validate_probe(entry):
    if (type(entry) is not dict or set(entry) != {'node','days','lead_days'}
            or entry['node'] != 'gway-001' or type(entry['days']) is not int
            or type(entry['lead_days']) is not int or not 1 <= entry['lead_days'] < entry['days'] <= 30):
        raise ValueError('invalid probe renewal policy')
    return entry


def valid_completion(record, identity):
    """Recognize the original exact receipt and new identity-bound receipts."""
    return (type(record) is dict and record.get("state") == "complete"
            and record.get("result") in ("rotated", "not_due")
            and (set(record) == {"state", "result"}
                 or (set(record) == {"state", "result", "identity"}
                     and record["identity"] == identity)))


def run(entry, state_dir, *, runner=None, bastion=None, probe=False, force=False, identity=None):
    entry = validate_probe(entry) if probe else validate(entry)
    if runner is None: runner = lambda item: invoke(item, probe=probe, force=force)
    prefix = 'probe-' if probe else 'feed-'
    identity = identity or ('probe' if probe else 'feed:' + entry['node'])
    if bastion is None:
        def bastion():
            checked = subprocess.run(['/usr/local/libexec/bastion-key-present', '--status'], capture_output=True, text=True, timeout=10)
            return checked.returncode == 0 and checked.stdout.strip() == 'present'
    if not bastion(): return 'bastion_unavailable'
    state_dir = Path(state_dir)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state_dir.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe renewal directory')
    lockfd = os.open(state_dir / (prefix + entry['node'] + '.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lockfd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError('unsafe renewal lock')
        fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = state_dir / (prefix + entry['node'] + '.json')
        if state.exists() or state.is_symlink():
            fd = os.open(state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024:
                    raise PermissionError('unsafe renewal state')
                previous = json.load(stream)
            if not valid_completion(previous, identity): raise RenewalUncertain('renewal requires reconciliation')
        started_at = int(time.time())
        atomic(state, {'state': 'uncertain', 'stage': 'dispatch', 'started_at': started_at})
        try:
            result = runner(entry)
            if probe and result not in ('not_due', 'rotated'):
                raise ProbeRenewalFailure('unverified_receipt')
        except Exception as exc:
            marker = {'state': 'uncertain', 'stage': 'dispatch_or_receipt', 'started_at': started_at}
            if probe:
                marker['reason'] = exc.reason if isinstance(exc, ProbeRenewalFailure) else 'unexpected_error'
            atomic(state, marker)
            raise
        if result not in ('not_due', 'rotated'): raise RuntimeError('invalid renewal result')
        atomic(state, {'state': 'complete', 'result': result, 'identity': identity})
        return result
    finally: os.close(lockfd)


class RenewalUncertain(RuntimeError):
    """A previous operation must be reconciled before dispatch."""
