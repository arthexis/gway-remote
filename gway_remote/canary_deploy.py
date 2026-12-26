"""Shared operator admission for installations on the 001 canary only."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import time

NODE = "gway-001"
WAIT_SECONDS = 900


def local():
    return socket.gethostname().split(".")[0] == NODE


def check_sample(row, now):
    """Use current-boot peaks. Historical firmware bits alone are not current alarms."""
    limits = {
        "epoch": (now - 15, now + 1),
        "samples": (5, 151),
        "missing": (0, 0),
        "uv": (0, 0),
        "flags": (0, 0xffffffff),
        "watchdog_s": (5, 15),
        "available_kib": (256 * 1024, 2**40),
        "temp_mc": (0, 79999),
        "gap_ms": (0, 4500),
        "io_busy_permille": (0, 1000),
    }
    for key, (low, high) in limits.items():
        value = row.get(key) if type(row) is dict else None
        if type(value) is not int or not low <= value <= high:
            raise RuntimeError(f"deployment deferred: missing or unsafe {key}")
    if row["flags"] & 0xf:
        raise RuntimeError("deployment deferred: power or thermal alarm")


def health():
    if not local():
        return
    path = Path("/run/user") / str(os.getuid()) / "gway-power-monitor/summary.json"
    if path.resolve(strict=True) != path:
        raise RuntimeError("unsafe monitor path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 2048):
            raise RuntimeError("unsafe monitor file")
        row = json.loads(stream.read(2049))
    check_sample(row, int(time.time()))
    boot = int(Path("/proc/sys/kernel/random/boot_id").read_text()[:8], 16)
    if row.get("boot") != boot:
        raise RuntimeError("wrong monitor boot")
    if row["io_busy_permille"] >= 950:
        # A short peak in the five-minute window is not sustained saturation.
        def busy():
            return int(Path("/sys/block/mmcblk0/stat").read_text().split()[9])
        start = time.monotonic()
        initial = busy()
        time.sleep(2)
        if (busy() - initial) >= 950 * (time.monotonic() - start):
            raise RuntimeError("deployment deferred: SD saturated")
    if int(Path("/sys/class/watchdog/watchdog0/timeleft").read_text()) < 5:
        raise RuntimeError("deployment deferred: watchdog margin")


def revision():
    """Check the workflow checkout itself, independently of each owner's SHA gate."""
    def output(*args):
        return subprocess.check_output(args, text=True, timeout=20).strip()
    head = output("git", "rev-parse", "HEAD")
    expected = os.environ.get("GITHUB_SHA", head)
    if (not re.fullmatch("[0-9a-f]{40}", expected) or expected != head or
            output("gh", "api", "repos/arthexis/gway-remote/branches/main",
                   "--jq", ".commit.sha") != expected):
        raise RuntimeError("superseded GWay Remote revision; deployment withheld")


def admit():
    if not local():
        raise RuntimeError("not the 001 deployment node")
    revision()
    health()


def _validate(path, fd):
    parent, held, named = path.parent.lstat(), os.fstat(fd), path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o022
            or not stat.S_ISREG(held.st_mode) or held.st_uid != os.geteuid()
            or held.st_nlink != 1 or held.st_mode & 0o077
            or not os.path.samestat(held, named)):
        raise PermissionError("unsafe operator deployment lock")


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.parent.resolve(strict=True) != path.parent:
        raise PermissionError("noncanonical deployment directory")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _validate(path, fd)
        start = time.monotonic()
        try:
            subprocess.run(["flock", "-w", str(WAIT_SECONDS), str(fd)],
                           pass_fds=(fd,), check=True)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("operator deployment lock unavailable within 900s") from exc
        _validate(path, fd)
        print(f"001 deployment lock acquired after {time.monotonic()-start:.2f}s", file=sys.stderr)
        yield
    finally:
        os.close(fd)


def publication_checks():
    """Validate the actual publishing process, including its approved checkout."""
    if not local():
        if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_NAME") == NODE:
            raise RuntimeError("unexpected deployment hostname")
        return
    if Path.home() != Path(pwd.getpwuid(os.geteuid()).pw_dir):
        raise PermissionError("unexpected deployment home")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        revision()
    health()


@contextmanager
def transaction():
    if not local():
        publication_checks()
        yield
        return
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    if Path.home() != home:
        raise PermissionError("unexpected deployment home")
    with locked(home / ".local/state/gway-remote/deploy.lock"):
        publication_checks()
        yield


if __name__ == "__main__":
    admit()
