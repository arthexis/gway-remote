"""Read and reconcile probe renewal evidence without exposing identities."""
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import time
import uuid

from .bearer_renewal_feed import PROBE_FAILURE_REASONS, atomic, valid_completion

EXECUTION_STATUS = Path('/var/lib/gway-mcp-execution-health/status.json')


def _read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 1024):
            raise PermissionError('unsafe renewal state')
        value = json.load(stream)
    if type(value) is not dict:
        raise ValueError('invalid renewal state')
    return value


def remote_status():
    result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                             '-o', 'ConnectTimeout=10', 'watchtower', 'sudo', '-n',
                             'gway-remote', 'probe-provision', 'gway-001', '--status'],
                            capture_output=True, timeout=30, check=True)
    if len(result.stdout) > 1024:
        raise ValueError('invalid remote status')
    data = json.loads(result.stdout)
    if (type(data) is not dict or set(data) != {'configured', 'pending', 'refresh_ready', 'parent_valid'}
            or any(type(data[k]) is not bool for k in ('configured', 'refresh_ready', 'parent_valid'))
            or (data['pending'] is not None and type(data['pending']) is not bool)):
        raise ValueError('invalid remote status')
    return data


def execution_status(path=EXECUTION_STATUS, *, now=time.time):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 4096:
                raise ValueError('unsafe execution status')
            data = json.load(stream)
        if type(data) is not dict:
            raise ValueError('invalid execution status')
        stamp = data.get('sample_at')
        if type(stamp) is not int or not 0 <= now() - stamp <= 1800:
            return 'stale'
        return 'ok' if data.get('execute') == 'ok' else 'not_ok'
    except (OSError, ValueError, TypeError):
        return 'unavailable'


def evidence(state_dir, *, remote=remote_status, execution=execution_status):
    state_dir = Path(state_dir)
    reason = None
    try:
        state = _read_private(state_dir / 'probe-gway-001.json')
        coordinator = state.get('state') if state.get('state') in ('uncertain', 'complete') else 'invalid'
        if coordinator == 'complete' and not valid_completion(state, 'probe'):
            coordinator = 'invalid'
        stage = state.get('stage') if state.get('stage') in ('dispatch', 'dispatch_or_receipt') else None
        if coordinator == 'uncertain' and state.get('reason') in PROBE_FAILURE_REASONS:
            reason = state['reason']
        started_at = state.get('started_at') if type(state.get('started_at')) is int else None
    except FileNotFoundError:
        coordinator = 'absent'
        stage, started_at = None, None
    except ValueError:
        coordinator = 'invalid'
        stage, started_at = None, None
    try:
        node = remote()
    except (OSError, ValueError, subprocess.SubprocessError):
        node = {'configured': None, 'pending': None, 'refresh_ready': None, 'parent_valid': None}
    return {'coordinator': coordinator, 'stage': stage, 'started_at': started_at, 'reason': reason, **node, 'execution': execution()}


def reconcile(state_dir, *, remote=remote_status, execution=execution_status):
    state_dir = Path(state_dir)
    info = state_dir.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe renewal directory')
    fd = os.open(state_dir / 'probe-gway-001.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError('unsafe renewal lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = evidence(state_dir, remote=remote, execution=execution)
        if (result['coordinator'] != 'uncertain' or result['configured'] is not True
                or result['pending'] is not False or result['refresh_ready'] is not True
                or result['parent_valid'] is not True or result['execution'] != 'ok'):
            return result, False
        source = state_dir / 'probe-gway-001.json'
        archive = state_dir / ('probe-gway-001.reconciled-' + uuid.uuid4().hex + '.json')
        os.link(source, archive, follow_symlinks=False)
        atomic(state_dir / ('probe-reconciliation-' + uuid.uuid4().hex + '.json'),
               {'reconciled_at': int(time.time()), 'evidence': result, 'archive': archive.name})
        os.unlink(source)
        directory = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
        return result, True
    finally:
        os.close(fd)
