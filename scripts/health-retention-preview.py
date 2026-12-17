"""Advisory storage inventory; no deletion or eligibility for deletion."""
import argparse
import json
import os
from pathlib import Path
import pwd
import stat
import time

ROOTS = {'pip': '.cache/pip', 'uv': '.cache/uv', 'go': '.cache/go-build'}
QUOTAS = {'pip': 256, 'uv': 512, 'go': 512}


def inventory(path, uid, *, limit=100000, seconds=10):
    path = Path(path)
    row = dict(path=str(path), deletable=False, bytes=None, status='blocked',
               reason='activity and ownership proof required')
    deadline = time.monotonic() + seconds
    try:
        if not path.is_absolute() or '..' in path.parts or path == Path('/'):
            raise ValueError('invalid path')
        for part in (*reversed(path.parents), path):
            if not stat.S_ISDIR(part.lstat().st_mode):
                raise ValueError('unsafe path component')
        root = path.lstat()
        if root.st_uid != uid:
            raise ValueError('unexpected owner')
        total, count, newest = 0, 0, root.st_mtime
        # fwalk uses directory descriptors and does not follow symlinks.
        def scan_error(exc):
            raise exc
        for _, dirs, files, fd in os.fwalk(path, follow_symlinks=False, onerror=scan_error):
            for name in dirs + files:
                count += 1
                if count > limit or time.monotonic() >= deadline:
                    raise ValueError('scan budget exhausted')
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if info.st_dev != root.st_dev or info.st_uid != uid:
                    raise ValueError('foreign filesystem or owner')
                if name in ('.git', '.hg', '.svn') or 'backup' in name.lower():
                    raise ValueError('repository or backup marker')
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_blocks * 512
                elif not stat.S_ISDIR(info.st_mode):
                    raise ValueError('symlink, shared inode or special file')
                newest = max(newest, info.st_mtime)
        row.update(bytes=total, status='observed',
                   age_days=max(0,(time.time()-newest)/86400))
    except FileNotFoundError:
        row.update(status='absent_or_changed', reason='path absent or changed')
    except (OSError, ValueError) as exc:
        row['reason'] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return row


def preview(home, uid, quotas, artifact_days=7):
    if set(quotas) != set(ROOTS) or any(type(x) is not int or not 1 <= x <= 16384 for x in quotas.values()):
        raise ValueError('invalid cache quota')
    if type(artifact_days) is not int or not 1 <= artifact_days <= 365:
        raise ValueError('invalid artifact age')
    rows = []
    for name, relative in ROOTS.items():
        row = inventory(Path(home) / relative, uid)
        row.update(name=name, quota_bytes=quotas[name]*1048576,
                   excess_bytes=None if row['bytes'] is None else max(0,row['bytes']-quotas[name]*1048576))
        rows.append(row)
    row = inventory(Path(home) / '.cache/gway/temporary-artifacts', uid)
    row.update(name='managed-temporary-artifacts', minimum_idle_days=artifact_days)
    rows.append(row)
    return dict(schema=1, dry_run=True, deletion_enabled=False, entries=rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--quotas', default=json.dumps(QUOTAS))
    parser.add_argument('--artifact-days', type=int, default=7)
    args = parser.parse_args(argv)
    uid = os.geteuid()
    if uid == 0 or uid != os.getuid():
        parser.error('run as a non-root appliance account')
    home = Path(pwd.getpwuid(uid).pw_dir)
    print(json.dumps(preview(home, uid, json.loads(args.quotas), args.artifact_days)))


if __name__ == '__main__':
    main()
