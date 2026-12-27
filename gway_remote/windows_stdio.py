"""Windows counterpart of POSIX session groups and selectable stdio."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from .mcp_source_stdio import SourceProtocolError

kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.CreateJobObjectW.restype = w.HANDLE
kernel.SetInformationJobObject.argtypes = [w.HANDLE, w.DWORD, c.c_void_p, w.DWORD]
kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
kernel.CloseHandle.argtypes = [w.HANDLE]


class Limits(c.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
        ("minimum", c.c_size_t), ("maximum", c.c_size_t), ("count", w.DWORD),
        ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
        ("io", c.c_uint64 * 6), ("process_memory", c.c_size_t),
        ("memory", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t),
    ]


# Block before spawning any provider until the parent has assigned the job.
# EOF on parent death before assignment cannot launch the executable.
_START = """import os, subprocess, sys
if os.read(0, 1) == b'!':
    sys.exit(subprocess.call(sys.argv[1:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))
"""


class WindowsPipes:
    def __init__(self, registration, deadline):
        if (registration.source_id != "tabletop" or registration.run_as != "current_user"
                or not Path(registration.executable).is_absolute()):
            raise SourceProtocolError("invalid_provider")
        from .native_receiver import active_request
        self.cancelled = active_request.get()
        self.deadline = deadline
        self.process = None
        self.job = kernel.CreateJobObjectW(None, None)
        if not self.job:
            raise c.WinError(c.get_last_error())
        try:
            # KILL_ON_JOB_CLOSE | JOB_MEMORY | ACTIVE_PROCESS
            limits = Limits(flags=0x2208, memory=512 << 20, count=8)
            if not kernel.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)):
                raise c.WinError(c.get_last_error())
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _START, *registration.argv],
                env={"SystemRoot": os.environ["SystemRoot"]},
                cwd=Path(registration.executable).parent,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            if not kernel.AssignProcessToJobObject(self.job, self.process._handle):
                raise c.WinError(c.get_last_error())
            self.write(b"!")
        except BaseException:
            self.close()
            raise

    def close(self):
        kernel.CloseHandle(self.job)
        if self.process:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=2)
            self.process.stdin.close()
            self.process.stdout.close()

    def _bounded(self, operation):
        # Anonymous pipes cannot be selected. Keep Ctrl+C on the main thread.
        result = queue.Queue()

        if self.cancelled():
            raise SourceProtocolError("provider_timeout")

        def perform():
            try:
                result.put(operation())
            except (OSError, ValueError):
                result.put(None)

        threading.Thread(target=perform, daemon=True).start()
        while (remaining := self.deadline - time.monotonic()) > 0:
            if self.cancelled():
                raise SourceProtocolError("provider_timeout")
            try:
                value = result.get(timeout=min(remaining, .1))
            except queue.Empty:
                continue
            if value is None:
                raise SourceProtocolError("provider_unavailable")
            return value
        raise SourceProtocolError("provider_timeout")

    def write(self, data):
        def send():
            pending = memoryview(data)
            while pending:
                written = self.process.stdin.write(pending)
                if not written:
                    raise BrokenPipeError()
                pending = pending[written:]
            return True
        self._bounded(send)

    def read(self):
        return self._bounded(lambda: self.process.stdout.read(8192))
