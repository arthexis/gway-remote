"""Bounded pinned OpenSSH master and opt-in AgentOps status lane."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import stat
import subprocess
import sys
import tempfile
from threading import BoundedSemaphore, Lock
import time

from .mcp_read_ssh_mux import _binding

_FLAG = "GWAY_MCP_WARM_AGENTOPS_STATUS_001"
_SCOPE = ContextVar("warm_agentops_status", default=False)
_IDLE = 30
_MAX_AGE = 120


@contextmanager
def status_scope():
    token = _SCOPE.set(os.environ.get(_FLAG) == "1")
    try:
        yield
    finally:
        _SCOPE.reset(token)


def applies(node, request):
    return (_SCOPE.get() and node.node == request.get("node") == "gway-001"
            and request.get("operation") == "provider_read"
            and request.get("provider") == "agentops" and request.get("tool") == "status"
            and request.get("arguments") == {})


class _Master:
    def __init__(self, node, argv, binding):
        # Recheck the enrolled fingerprint before any new authentication.
        node.__post_init__()
        self.directory = tempfile.TemporaryDirectory(prefix="gw-status-", dir="/tmp")
        self.path = self.directory.name + "/s"
        self.binding = binding
        self.created = time.monotonic()
        self.options = ["-S", self.path, "-a", "-x"]
        self.argv = argv

    def control(self, action):
        r = subprocess.run(self.argv[:1] + self.options + ["-O", action] + self.argv[1:-1],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=1, check=False)
        return r.returncode == 0

    def present(self):
        try:
            s = os.lstat(self.path)
        except FileNotFoundError:
            return False
        if not stat.S_ISSOCK(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise PermissionError("unsafe warm SSH control socket")
        return True

    def start(self):
        cmd = self.argv[:1] + self.options + [
            "-M", "-N", "-f", "-o", f"ControlPersist={_IDLE}s",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
        ] + self.argv[1:-1]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=6, check=False)
        return r.returncode == 0 and self.present()

    def close(self):
        # Stop accepting channels; accepted channels may finish. The SSH idle
        # timeout is the backstop if the socket or local command is unavailable.
        try:
            if self.present():
                self.control("stop")
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            self.directory.cleanup()
        except OSError:
            pass  # the private socket is never used again

    def dispatch(self, runner, **kwargs):
        # A successful subprocess must have used this master. OpenSSH ordinarily
        # falls back to a fresh socket if multiplexing races an idle expiry.
        # Explicitly prevent a network fallback on the channel invocation.
        cmd = self.argv[:1] + self.options + ["-o", "ProxyCommand=/bin/false",
                                               "-o", "ControlMaster=no"] + self.argv[1:]
        return runner(cmd, **kwargs)


class _Pool:
    def __init__(self, *, metric="gway_mcp_warm_status_ssh", channels=4):
        self.master = None
        self.lock = Lock()
        self.slots = BoundedSemaphore(channels)
        self.metric = metric

    def _retire(self, current):
        if current is not None and self.master is current:
            self.master = None
            current.close()

    def _get(self, node, argv):
        if not self.lock.acquire(timeout=7):
            return None, "fresh_lock_busy"
        try:
            binding = _binding(node)
            current = self.master
            if current is not None and current.binding != binding:
                self._retire(current)
                # A stale pinned node object must not authorize a changed peer.
                node.__post_init__()
                current = None
            if current is not None and time.monotonic() - current.created < _MAX_AGE:
                try:
                    if current.present() and current.control("check"):
                        return current, "reused"
                except (OSError, subprocess.SubprocessError) as exc:
                    if isinstance(exc, PermissionError):
                        raise
            recovering = current is not None
            self._retire(current)
            master = None
            try:
                master = _Master(node, argv, binding)
                ready = master.start()
                if _binding(node) != binding:
                    raise PermissionError("SSH pin changed while authenticating")
                if ready:
                    self.master = master
                    return master, "recovered" if recovering else "cold"
            except PermissionError:
                raise
            except (OSError, subprocess.SubprocessError):
                pass
            finally:
                if master is not None and self.master is not master:
                    master.close()
            # No provider request was sent; the original pinned transport is safe.
            return None, "fresh_setup_unavailable"
        finally:
            self.lock.release()

    def run(self, node, argv, runner, **kwargs):
        started = time.monotonic()
        mode, outcome, setup_ms = "fresh_busy", "error", 0
        reserved = self.slots.acquire(blocking=False)
        try:
            master = None
            if reserved:
                master, mode = self._get(node, argv)
                setup_ms = int((time.monotonic() - started) * 1000)
            if "timeout" in kwargs:
                # Opening/checking a master spends the existing request budget.
                remaining = kwargs["timeout"] - (time.monotonic() - started)
                if remaining <= 0:
                    raise subprocess.TimeoutExpired("ssh", kwargs["timeout"])
                kwargs["timeout"] = remaining
            if master is None:
                # Still apply current pin and file checks if this caller is not
                # joining the shared master.
                _binding(node)
                node.__post_init__()
                reply = runner(argv, **kwargs)
            else:
                if _binding(node) != master.binding:
                    with self.lock:
                        self._retire(master)
                    raise PermissionError("SSH pin changed before warm dispatch")
                try:
                    reply = master.dispatch(runner, **kwargs)
                except (OSError, subprocess.SubprocessError) as exc:
                    # Once an RPC has been attempted, never replay it. The next
                    # independent request can establish a new master.
                    if not isinstance(exc, subprocess.CalledProcessError) or exc.returncode == 255:
                        with self.lock:
                            self._retire(master)
                    raise
            outcome = "ok"
            return reply
        finally:
            if reserved:
                self.slots.release()
            # Fixed labels and timings only: no addresses, paths, tokens or arguments.
            try:
                print(self.metric + " " + json.dumps({
                    "mode": mode, "outcome": outcome, "setup_ms": setup_ms,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                }, separators=(",", ":")), file=sys.stderr, flush=True)
            except OSError:
                pass


_POOL = _Pool()


def run(node, argv, runner, **kwargs):
    return _POOL.run(node, argv, runner, **kwargs)
