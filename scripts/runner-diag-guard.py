#!/usr/bin/env python3
"""RAM-only runner trace hygiene. Never persist a raw diagnostic line."""
from __future__ import annotations

import ctypes
import dataclasses
import os
from pathlib import Path
import re
import select
import stat
import syslog
import time

MIB = 1024 * 1024
CAP = 128 * MIB
HIGH = 80 * MIB
LOW = 56 * MIB
MIN_AGE = 3
PAGE = re.compile(r"^(Runner|Worker)_\d{8}-\d{6}-utc\.log$")
ERROR = re.compile(rb"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ (ERR |CRIT) ")
CHUNK = 64 * 1024
PREFIX = 96
WATCH = 0x00000002 | 0x00000008 | 0x00000080 | 0x00000100 | 0x00000200
PATH = Path("/home/arthe/actions-runner/_diag")


def checked_mount(path, mountinfo=Path("/proc/self/mountinfo")):
    """Require the specific bounded tmpfs mount, not a directory on the SD."""
    if path.is_symlink() or not path.is_dir():
        return False
    match = str(path).replace(" ", r"\040")
    for line in mountinfo.read_text().splitlines():
        fields = line.split()
        if len(fields) > 6 and fields[4] == match and "-" in fields:
            if fields[fields.index("-") + 1] != "tmpfs":
                return False
            v = os.statvfs(path)
            return 0 < v.f_blocks * v.f_frsize <= CAP
    return False


@dataclasses.dataclass
class Position:
    offset: int = 0
    prefix: bytes = b""
    at_line_start: bool = True


def classify_chunk(position, data):
    """Keep only a bounded prefix of each line; return fixed severity labels."""
    results = []
    for part in data.splitlines(keepends=True):
        if position.at_line_start and len(position.prefix) < PREFIX:
            position.prefix = (position.prefix + part)[:PREFIX]
        complete = part.endswith(b"\n")
        if complete:
            match = ERROR.match(position.prefix)
            if match:
                results.append("critical" if match.group(1) == b"CRIT" else "error")
            position.prefix = b""
            position.at_line_start = True
        elif len(position.prefix) >= PREFIX:
            position.at_line_start = False
    return results


def open_runner_inodes(proc=Path("/proc")):
    """A pressure cleanup must not unlink any open runner/worker log."""
    keys = set()
    for entry in proc.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            name = (entry / "comm").read_text().strip()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if not name.startswith("Runner."):
            continue
        try:
            for fd in (entry / "fd").iterdir():
                try:
                    metadata = fd.stat()
                    keys.add((metadata.st_dev, metadata.st_ino))
                except (FileNotFoundError, ProcessLookupError):
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
        # PermissionError intentionally propagates: unknown live ownership
        # means no deletion is safe.
    return keys


class Guard:
    def __init__(self, path, *, notify, clock=time.time, open_inodes=open_runner_inodes,
                 require_mount=checked_mount, used=None):
        self.path = Path(path)
        if not require_mount(self.path):
            raise RuntimeError("runner diagnostics is not the approved RAM mount")
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.notify = notify
        self.clock = clock
        self.open_inodes = open_inodes
        self.used = used or self._usage
        self.positions = {}
        self.last_notice = {}
        self.root_key = self.key(os.fstat(self.fd))

    @staticmethod
    def key(st):
        return st.st_dev, st.st_ino

    def close(self):
        os.close(self.fd)

    def _usage(self):
        v = os.fstatvfs(self.fd)
        return (v.f_blocks - v.f_bfree) * v.f_frsize

    def report(self, category):
        now = self.clock()
        if now - self.last_notice.get(category, float("-inf")) >= 60:
            self.last_notice[category] = now
            self.notify("runner_diagnostics " + category)

    def pages(self):
        pages = []
        for name in os.listdir(self.fd):
            match = PAGE.fullmatch(name)
            if not match:
                continue
            try:
                st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid():
                pages.append((name, match.group(1).lower(), st))
        return pages

    def read(self, page):
        name, kind, metadata = page
        key = self.key(metadata)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return
        except OSError:
            self.report("read_failed")
            return
        try:
            st = os.fstat(fd)
            if self.key(st) != key or not stat.S_ISREG(st.st_mode):
                return
            position_key = (name, *key)
            pos = self.positions.setdefault(position_key, Position())
            if st.st_size < pos.offset:
                pos = self.positions[position_key] = Position()
            os.lseek(fd, pos.offset, os.SEEK_SET)
            # Drain new bytes only. Each file is a small rotating runner page.
            remaining = st.st_size - pos.offset
            while remaining > 0:
                data = os.read(fd, min(CHUNK, remaining))
                if not data:
                    break
                pos.offset += len(data)
                remaining -= len(data)
                for severity in classify_chunk(pos, data):
                    self.report(kind + "_" + severity)
        finally:
            os.close(fd)

    def scan(self):
        if self.key(self.path.stat()) != self.root_key:
            raise RuntimeError("runner diagnostic mount changed")
        pages = self.pages()
        for page in pages:
            self.read(page)
        live_keys = {(name, *self.key(st)) for name, _, st in pages}
        self.positions = {k: v for k, v in self.positions.items() if k in live_keys}
        if self.used() < HIGH:
            return
        self.report("pressure")
        try:
            active = self.open_inodes()
        except (OSError, ValueError):
            self.report("open_file_evidence_unavailable")
            return
        newest = {}
        for name, kind, st in pages:
            newest[kind] = max(newest.get(kind, ""), name)
        for name, kind, st in sorted(pages, key=lambda p: (p[2].st_mtime_ns, p[0])):
            if self.used() <= LOW:
                return
            if (name == newest[kind] or self.key(st) in active
                    or self.clock() - st.st_mtime < MIN_AGE):
                continue
            try:
                current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
                if self.key(current) != self.key(st) or current.st_mtime_ns != st.st_mtime_ns:
                    continue
                pos = self.positions.get((name, *self.key(st)))
                if pos is None or pos.offset < current.st_size:
                    continue
                os.unlink(name, dir_fd=self.fd)
            except (FileNotFoundError, PermissionError):
                continue
        if self.used() >= HIGH:
            self.report("pressure_no_safe_closed_page")


def main():
    syslog.openlog("gway-runner-diagnostics", logoption=syslog.LOG_PID, facility=syslog.LOG_USER)
    notify = lambda message: syslog.syslog(syslog.LOG_ERR, message)
    guard = Guard(PATH, notify=notify)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        guard.close()
        raise OSError(ctypes.get_errno(), "inotify_init1")
    try:
        if libc.inotify_add_watch(fd, os.fsencode(PATH), WATCH) < 0:
            raise OSError(ctypes.get_errno(), "inotify_add_watch")
        while True:
            guard.scan()
            if select.select([fd], [], [], 15)[0]:
                try:
                    os.read(fd, CHUNK)
                except BlockingIOError:
                    pass
                time.sleep(0.2)   # coalesce access to busy logs
    finally:
        os.close(fd)
        guard.close()


if __name__ == "__main__":
    main()
