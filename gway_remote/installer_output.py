"""Bounded installer output in a dedicated component publishing process."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import select
import socket
import sys
import threading

from .logs import NAMES, sanitize

TAIL_BYTES = 64 * 1024
KEEP_FAILURES = 4
_ERROR = re.compile(rb"(?im)^(?:fatal:|error:|traceback \()[^\n]*\n")


def _journal(name, sha, filename, outcome, error):
    # Native journal fields, single-line sanitized message, no arbitrary stdout.
    message = " ".join(sanitize(str(error)).split())[:500]
    run = os.environ.get("GITHUB_RUN_ID", "")
    run_field = f"GITHUB_RUN_ID={run}\n" if re.fullmatch("[0-9]{1,20}", run) else ""
    event = (f"PRIORITY=3\nSYSLOG_IDENTIFIER=gway-remote\nGWAY_COMPONENT={name}\n"
             f"GWAY_REVISION={sha}\nGWAY_ATTEMPT={filename}\n"
             f"{run_field}MESSAGE=Installer {outcome} {message}")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.setblocking(False)
        client.sendto(event.encode("utf-8", "replace"), "/run/systemd/journal/socket")


def _persist(directory, name, filename, tail, truncated):
    folder = Path(directory) / "logs" / "failures"
    if folder.is_symlink() or folder.parent.is_symlink():
        raise OSError("unsafe log directory")
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    # Never publish the middle of a credential split by the ring boundary.
    raw = bytes(tail)
    if truncated:
        raw = raw.partition(b"\n")[2]
    data = sanitize(raw.decode("utf-8", "replace")).encode()
    if truncated or len(data) > TAIL_BYTES:
        marker = b"[TRUNCATED]\n"
        if len(data) > TAIL_BYTES - len(marker):
            data = data[-(TAIL_BYTES - len(marker)):].partition(b"\n")[2]
        data = marker + data
    temp = folder / f".{name}.pending"
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, folder / filename)
        finally:
            temp.unlink(missing_ok=True)
    # Only artifacts in our own namespace. Legacy logs are never rotated.
    previous = sorted((p for p in folder.glob(f"*-{name}-????????????.log")
                       if p.name != filename and p.is_file() and not p.is_symlink()
                       and re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-" + re.escape(name)
                                        + r"-[a-f0-9]{12}\.log", p.name)), reverse=True)
    for old in previous[KEEP_FAILURES - 1:]:
        old.unlink(missing_ok=True)
    fd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class _Tail:
    def __init__(self, directory, name, filename):
        self.identity = directory, name, filename
        self.data = bytearray()
        self.truncated = False
        self.checkpoint = None
        self.done = threading.Event()

    def save(self, end=None):
        data = bytes(self.data[:end])
        if self.checkpoint == data:
            return
        try:
            _persist(*self.identity, data, self.truncated)
            self.checkpoint = data
        except OSError:
            pass  # Never mask the installer outcome or prevent the receipt.

    def drain(self, reader):
        remaining = None
        with reader:
            while True:
                # A descendant can hold stdout open indefinitely. After return
                # drain at most one pipe capacity, including every queued byte.
                if self.done.is_set() and remaining is None:
                    remaining = fcntl.fcntl(reader, fcntl.F_GETPIPE_SZ)
                if not select.select([reader], [], [], 0.05)[0]:
                    if remaining is not None:
                        return
                    continue
                chunk = os.read(reader.fileno(), min(remaining or 16384, 16384))
                if not chunk:
                    return
                self.data.extend(chunk)
                if len(self.data) > TAIL_BYTES:
                    self.truncated = True
                    del self.data[:-TAIL_BYTES]
                if self.checkpoint is None:
                    match = _ERROR.search(self.data)
                    if match:
                        self.save(match.end())
                if remaining is not None:
                    remaining -= len(chunk)
                    if remaining == 0:
                        return


@contextmanager
def capture_installation(directory, name, sha, filename):
    """Capture Python and inherited subprocess descriptors, including verification."""
    if (name not in NAMES or not re.fullmatch(r"[0-9a-fA-F]{40}", sha)
            or not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-" + re.escape(name)
                                + "-" + sha[:12].lower() + r"\.log", filename)):
        raise ValueError("invalid capture identity")
    tail = _Tail(directory, name, filename)
    sys.stdout.flush()
    sys.stderr.flush()
    read_fd, writer = os.pipe()
    saved = os.dup(1), os.dup(2)
    reader = os.fdopen(read_fd, "rb", buffering=0)
    worker = threading.Thread(target=tail.drain, args=(reader,), daemon=True)
    try:
        try:
            worker.start()
        except BaseException:
            reader.close()
            os.close(writer)
            raise
        try:
            os.dup2(writer, 1)
            os.dup2(writer, 2)
            try:
                yield
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(writer)
            tail.done.set()
            worker.join()
    except BaseException as error:
        tail.save()
        outcome = "failed" if isinstance(error, Exception) else "interrupted"
        try:
            _journal(name, sha, filename, outcome, error)
        except OSError:
            pass
        raise
    finally:
        os.close(saved[0])
        os.close(saved[1])
