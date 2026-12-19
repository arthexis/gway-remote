import asyncio
import os
import pwd
import re
import stat
import sys
from pathlib import Path

async def prepare_display_acl(display):
    match = re.fullmatch(r'/run/user/([1-9][0-9]*)/(wayland-[0-9]+)', str(display))
    if not match:
        raise RuntimeError('Invalid Wayland display path')
    uid = int(match[1])
    pwd.getpwuid(uid)
    flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
    base = os.open('/run/user', flags | os.O_DIRECTORY)
    try:
        base_info = os.fstat(base)
        if base_info.st_uid != 0 or base_info.st_mode & 0o022:
            raise RuntimeError('Unsafe runtime base')
        runtime = os.open(match[1], flags | os.O_DIRECTORY, dir_fd=base)
        try:
            info = os.fstat(runtime)
            if info.st_uid != uid or info.st_mode & 0o007:
                raise RuntimeError('Unsafe Wayland runtime')
            socket = os.open(match[2], flags, dir_fd=runtime)
            try:
                info = os.fstat(socket)
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
                    raise RuntimeError('Unsafe Wayland socket')
                for fd, acl in ((runtime, 'u:vnc:rx'), (socket, 'u:vnc:rwx')):
                    proc = await asyncio.create_subprocess_exec(
                        '/usr/bin/setfacl', '-m', acl, '--',
                        '/proc/self/fd/' + str(fd), pass_fds=(fd,))
                    if await proc.wait() != 0:
                        raise RuntimeError('Wayland ACL update failed')
                    if fd == runtime and os.fstat(runtime).st_mode & 0o022:
                        raise RuntimeError('Unsafe runtime ACL after update')
                current = os.stat(match[2], dir_fd=runtime, follow_symlinks=False)
                parent = os.stat(match[1], dir_fd=base, follow_symlinks=False)
                for expected, actual in ((os.fstat(socket), current), (os.fstat(runtime), parent)):
                    if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
                        raise RuntimeError('Wayland path replaced during ACL update')
            finally:
                os.close(socket)
        finally:
            os.close(runtime)
    finally:
        os.close(base)

def main():
    vendor = Path('/usr/sbin/wayvnc-control.py')
    info = vendor.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError('Unsafe WayVNC vendor controller')
    source = vendor.read_text()
    old = """proc = await asyncio.create_subprocess_shell('setfacl -m "u:vnc:rwx" {} {}'.format(Path(display).parent, display))"""
    lines = source.splitlines()
    matches = [i for i, line in enumerate(lines) if line.strip() == old]
    if len(matches) != 1:
        raise RuntimeError('Unsupported WayVNC controller; review package update')
    i = matches[0]
    indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
    if lines[i + 1].strip() != 'await proc.wait()':
        raise RuntimeError('Unsupported WayVNC ACL completion')
    lines[i:i+2] = [indent + 'await _gway_prepare_display_acl(display)']
    code = compile('\n'.join(lines) + '\n', str(vendor), 'exec')
    if sys.argv[1:] == ['--check']:
        sys.exit(0)
    sys.path.insert(0, str(vendor.parent))
    sys.argv[0] = str(vendor)
    exec(code, {'__name__': '__main__', '__file__': str(vendor), '_gway_prepare_display_acl': prepare_display_acl})


if __name__ == '__main__':
    main()
