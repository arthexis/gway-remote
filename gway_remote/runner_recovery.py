"""Alert-only watchdog for the repository-scoped Actions runner on 001."""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError

from .github_health_watch import GitHubReadOnly
from .notify_cli import main as notify

REPO = 'arthexis/gway-remote'
RUNNER = 'gway-001'
UNIT = 'actions.runner.arthexis-gway-remote.gway-001.service'
LABELS = {'self-hosted', 'linux', 'arm64', 'gway-001'}


def pages(api, path, key):
    items = []
    for page in range(1, 6):
        result = api.get(f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')
        rows = result[key]
        if not isinstance(rows, list):
            raise ValueError('invalid GitHub response')
        items.extend(rows)
        if len(rows) < 100:
            return items
    raise ValueError('GitHub response exceeds page limit')


def runner_state(api):
    runners = pages(api, '/repos/' + REPO + '/actions/runners', 'runners')
    matches = [r for r in runners if r.get('name') == RUNNER]
    if len(matches) != 1:
        return 'unregistered'
    runner = matches[0]
    if not LABELS <= {label['name'].lower() for label in runner['labels']}:
        return 'label_mismatch'
    if runner.get('status') != 'online':
        return 'offline'
    if runner.get('busy') is True:
        return 'busy'
    if runner.get('busy') is not False:
        return 'unknown'
    return 'idle'


def evidence(api):
    base = '/repos/' + REPO
    current = runner_state(api)
    if current != 'idle':
        return current, {}
    runs = (pages(api, base + '/actions/runs?status=queued', 'workflow_runs') +
            pages(api, base + '/actions/runs?status=in_progress', 'workflow_runs'))
    candidates = {}
    for run in runs:
        if run.get('status') not in ('queued', 'in_progress'):
            continue
        run_id = run.get('id')
        if type(run_id) is not int or run_id <= 0:
            raise ValueError('invalid run id')
        for job in pages(api, f'{base}/actions/runs/{run_id}/jobs', 'jobs'):
            if job.get('status') != 'queued' or job.get('runner_id') not in (None, 0):
                continue
            if {label.lower() for label in job['labels']} != LABELS:
                continue
            created = dt.datetime.fromisoformat(job['created_at'].replace('Z', '+00:00'))
            if created.tzinfo is None or type(job.get('id')) is not int or job['id'] <= 0:
                raise ValueError('invalid job metadata')
            candidates[str(job['id'])] = (run_id, created)
    current = runner_state(api)
    return current, candidates if current == 'idle' else {}


def local_evidence():
    service = subprocess.run(['systemctl', 'is-active', '--quiet', UNIT],
                             check=False, timeout=5).returncode == 0
    ps = subprocess.run(['ps', '-eo', 'comm='], check=True, capture_output=True,
                        text=True, timeout=5).stdout.splitlines()
    listeners = sum(line.strip() == 'Runner.Listener' for line in ps)
    workers = sum(line.strip() == 'Runner.Worker' for line in ps)
    print(f'local_runner active={int(service)} listeners={listeners} workers={workers}', flush=True)
    if not service or not listeners or workers:
        return False
    return True


def log_listener_evidence():
    # Never relay messages. Keep only fixed categories and the journal's timestamp.
    try:
        result = subprocess.run(['journalctl', '--unit', UNIT, '--since=-2h', '-n', '160',
                                 '--no-pager', '-o', 'json'],
                                check=True, capture_output=True, text=True, timeout=5)
        latest = {}
        for line in result.stdout.splitlines():
            row = json.loads(line)
            message = row.get('MESSAGE')
            stamp = row.get('__REALTIME_TIMESTAMP')
            if not isinstance(message, str) or not isinstance(stamp, str) or not stamp.isdecimal():
                continue
            message = message.lower()
            for category, needles in (
                ('job_started', ('running job:',)),
                ('listening', ('listening for jobs',)),
                ('connected', ('connected to github',)),
                ('connection_error', ('failed to connect', 'connection lost', 'session conflict')),
            ):
                if any(needle in message for needle in needles):
                    latest[category] = stamp
        for category, stamp in sorted(latest.items()):
            print(f'runner_journal category={category} observed_us={stamp}')
        if not latest:
            print('runner_journal evidence=unavailable_or_no_matching_events')
    except (OSError, ValueError, subprocess.SubprocessError):
        print('runner_journal evidence=unavailable')


def save(path, state):
    tmp = path.with_suffix('.tmp')
    with tmp.open('w') as stream:
        json.dump(state, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def cycle(api, now, path):
    old = json.loads(path.read_text()) if path.exists() else {}
    status, candidates = evidence(api)
    if status == 'idle' and not local_evidence():
        status = 'local_not_idle'
        candidates = {}
    print(f'runner_watch status={status} matching_queued={len(candidates)}', flush=True)
    now_epoch = int(now.timestamp())
    state = {}
    for job_id, (run_id, created) in candidates.items():
        previous = old.get(job_id, {})
        record = {'sample': now_epoch, 'alert_at': previous.get('alert_at'),
                  'notified': previous.get('notified', False), 'run': run_id}
        age = int((now - created).total_seconds())
        previous_sample = previous.get('sample', 0)
        if age >= 300 and 30 <= now_epoch - previous_sample <= 180:
            if record['alert_at'] is None:
                record['alert_at'] = now_epoch
                print(f'runner_stall job={job_id} run={run_id} queued_seconds={age}')
                log_listener_evidence()
        state[job_id] = record
    for job_id, prev in old.items():
        if job_id in state or not prev.get('alert_at'):
            continue
        if not job_id.isascii() or not job_id.isdecimal():
            raise ValueError('invalid state job id')
        # Don't mark resolved merely because busy/offline or a listing changed.
        job = api.get(f'/repos/{REPO}/actions/jobs/{job_id}')
        if job.get('status') in ('in_progress', 'completed'):
            reason = 'assigned' if job.get('runner_name') == RUNNER else 'left_queue'
            print(f'runner_stall_resolved job={job_id} reason={reason}')
        else:
            state[job_id] = dict(prev, sample=0)
    save(path, state)
    failed = False
    for job_id, record in state.items():
        if job_id not in candidates or not record['alert_at'] or record['notified']:
            continue
        observed = dt.datetime.fromtimestamp(record['alert_at'], dt.timezone.utc).isoformat()
        result = notify(['001 CI job stalled', '--severity=warning',
                         f'--message=Job {job_id} is waiting for gway-001. '
                         f'https://github.com/{REPO}/actions/runs/{record["run"]}',
                         f'--id=runner-stall-{job_id}', f'--time={observed}'])
        if result == 0:
            record['notified'] = True
            save(path, state)
            print(f'runner_stall_alert_queued job={job_id}')
        else:
            failed = True
            print(f'runner_stall_alert_unavailable job={job_id}', file=sys.stderr)
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preflight', action='store_true', help='verify API access only')
    parser.add_argument('--state-dir', default='~/.local/state/gway-remote/runner-watchdog')
    args = parser.parse_args(argv)
    try:
        api = GitHubReadOnly(os.environ.get('GITHUB_TOKEN'))
        if args.preflight:
            current = runner_state(api)
            api.get('/repos/' + REPO + '/actions/runs?per_page=1')
            print(f'runner_watch_preflight status={current}')
            return 0 if current in {'idle', 'busy', 'offline'} else 1
        directory = Path(args.state_dir).expanduser()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (directory / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return cycle(api, dt.datetime.now(dt.timezone.utc), directory / 'state.json')
    except HTTPError as exc:
        print(f'runner_watch_unavailable github_http={exc.code}', file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print('runner_watch_unavailable error=' + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
