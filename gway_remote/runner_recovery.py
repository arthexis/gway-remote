"""Opt-in, bounded recovery for a stalled repository-scoped Actions runner."""
import argparse
import datetime as dt
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time

from .github_health_watch import GitHubReadOnly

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


def evidence(api, now, minimum_age):
    base = '/repos/' + REPO
    runners = pages(api, base + '/actions/runners', 'runners')
    matching = [r for r in runners if r.get('name') == RUNNER]
    if len(matching) != 1:
        return None
    runner = matching[0]
    labels = {x['name'].lower() for x in runner['labels']}
    if runner.get('status') != 'online' or runner.get('busy') is not False or not LABELS <= labels:
        return None
    runs = (pages(api, base + '/actions/runs?status=queued', 'workflow_runs') +
            pages(api, base + '/actions/runs?status=in_progress', 'workflow_runs'))
    candidates = []
    for run in runs:
        if run.get('status') not in ('queued', 'in_progress'):
            continue
        run_id = run.get('id')
        if type(run_id) is not int or run_id <= 0:
            raise ValueError('invalid run id')
        for job in pages(api, f'{base}/actions/runs/{run_id}/jobs', 'jobs'):
            if job.get('status') != 'queued' or job.get('runner_id') not in (None, 0):
                continue
            requested = {x.lower() for x in job['labels']}
            # Exact labels avoid guessing about additional runner requirements.
            if requested != LABELS:
                continue
            created = dt.datetime.fromisoformat(job['created_at'].replace('Z', '+00:00'))
            if (now - created).total_seconds() >= minimum_age:
                if type(job.get('id')) is not int:
                    raise ValueError('invalid job id')
                candidates.append(job['id'])
    # Refresh runner status after potentially slow job enumeration.
    runners = pages(api, base + '/actions/runners', 'runners')
    matches = [r for r in runners if r.get('name') == RUNNER]
    if len(matches) != 1 or matches[0].get('status') != 'online' or matches[0].get('busy') is not False:
        return None
    return set(candidates)


def local_idle():
    if subprocess.run(['systemctl', 'is-active', '--quiet', UNIT], check=False).returncode:
        return False
    # A worker means stopping this unit could interrupt a job. Failure to inspect
    # processes is unknown, never idle.
    ps = subprocess.run(['ps', '-eo', 'comm='], check=True, capture_output=True, text=True)
    return not any(line.strip() == 'Runner.Worker' for line in ps.stdout.splitlines())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='allow a bounded service restart')
    parser.add_argument('--state-dir', default='~/.local/state/gway-remote/runner-recovery')
    args = parser.parse_args(argv)
    directory = Path(args.state_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    with (directory / 'lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('recovery check already running')
            return 1
        try:
            api = GitHubReadOnly(os.environ.get('GITHUB_TOKEN'))
            now = dt.datetime.now(dt.timezone.utc)
            first = evidence(api, now, 600)
            if not first or not local_idle():
                print('no eligible stalled job and idle runner')
                return 0
            print('eligible queued job(s): ' + ', '.join(map(str, sorted(first))))
            if not args.apply:
                print('read-only check; pass --apply to permit recovery')
                return 0
            stamp = directory / 'last-attempt'
            if stamp.exists() and time.time() - stamp.stat().st_mtime < 3600:
                print('recovery cooldown active', file=sys.stderr)
                return 1
            # Independently repeat the full GitHub and local checks shortly before
            # action; require the same job to remain eligible.
            time.sleep(10)
            second = evidence(api, dt.datetime.now(dt.timezone.utc), 600)
            if not second or not first.intersection(second) or not local_idle():
                print('evidence changed; no restart')
                return 1
            # Record before attempting so failure and uncertain outcomes do not
            # create a restart loop. The directory is private to this operator.
            stamp.touch(mode=0o600)
            print('restarting idle runner; assignment may race this final check', flush=True)
            subprocess.run(['sudo', '-n', 'systemctl', 'restart', UNIT], check=True, timeout=90)
            if subprocess.run(['systemctl', 'is-active', '--quiet', UNIT], check=False).returncode:
                print('runner did not become active', file=sys.stderr)
                return 1
            time.sleep(30)
            for job_id in first.intersection(second):
                job = api.get(f'/repos/{REPO}/actions/jobs/{job_id}')
                if job.get('runner_name') == RUNNER and job.get('status') in ('in_progress', 'completed'):
                    print('runner picked up a qualifying job')
                    return 0
            print('assignment not verified after restart', file=sys.stderr)
            return 1
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print('runner recovery check failed: ' + type(exc).__name__, file=sys.stderr)
            return 1


def entrypoint():
    result = main()
    if result and '--apply' in sys.argv[1:]:
        try:
            subprocess.run(
                ['gway-remote', 'notify', 'Runner recovery needs attention',
                 '--message', 'Check runner recovery service logs on gway-001.',
                 '--severity', 'warning'],
                check=False, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            print('notification unavailable', file=sys.stderr)
    return result


if __name__ == '__main__':
    raise SystemExit(entrypoint())
