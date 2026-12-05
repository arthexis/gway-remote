"""Request-local, opt-in SSH multiplexing for the gway-001 read pilot.

No connection is shared across HTTP requests or with write operations. The
existing checked node transport still validates enrollment and its pin on
each RPC. OpenSSH authentication is reused only within that short request.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import stat
import subprocess
import tempfile
import time

_LOG = logging.getLogger(__name__)
_SCOPE = ContextVar("gway_read_ssh_mux", default=None)
_READ_OPS = frozenset({"provider_list", "provider_select", "provider_select_tool", "provider_read"})
_IDLE = 15
_MAX_AGE = 30


def _stamp(path):
    s = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise PermissionError("unsafe SSH pin material")
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _binding(node):
    return (node.node, node.wireguard_address, node.remote_user,
            node.ssh_host_alias, node.host_key_sha256,
            str(node.known_hosts), _stamp(node.known_hosts),
            str(node.identity_file), _stamp(node.identity_file))


class _Session:
    def __init__(self, path):
        self.path = path
        self.started = time.monotonic()
        self.binding = None
        self.last = None
        self.disabled = False

    def close(self):
        self.disabled = True
        if self.last is None or not os.path.lexists(self.path):
            return
        # Only the private, request-owned control socket can be addressed.
        argv = self.last[:-2] + ["-O", "exit", self.last[-2]]
        try:
            r = subprocess.run(argv, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=3, check=False)
            if r.returncode:
                _LOG.warning("read_ssh_mux_cleanup_unconfirmed")
        except (OSError, subprocess.SubprocessError):
            # ControlPersist is the independent idle expiry backstop.
            _LOG.warning("read_ssh_mux_cleanup_unconfirmed")

    def run(self, node, argv, runner, **kwargs):
        if self.disabled:
            return runner(argv, **kwargs)
        if time.monotonic() - self.started >= _MAX_AGE:
            self.close()
            return runner(argv, **kwargs)
        try:
            binding = _binding(node)
        except (OSError, ValueError):
            self.close()
            raise
        if self.binding is not None and self.binding != binding:
            self.close()
            raise PermissionError("SSH pin changed during read request")
        self.binding = binding
        args = argv[:1] + ["-o", "ControlMaster=auto",
                          "-o", f"ControlPersist={_IDLE}s",
                          "-o", "ControlPath=" + self.path] + argv[1:]
        self.last = args
        try:
            return runner(args, **kwargs)
        except BaseException:
            # Never retry a call whose remote result may be uncertain.
            self.close()
            raise


@contextmanager
def read_request_scope(arguments):
    """Opt in only for an explicitly targeted gway-001 HTTP request."""
    if (os.environ.get("GWAY_MCP_READ_SSH_MUX_001") != "1"
            or type(arguments) is not dict or arguments.get("node") != "gway-001"):
        yield
        return
    try:
        tmp = tempfile.TemporaryDirectory(prefix="gway-mux-", dir="/tmp")
    except OSError:
        # Resource exhaustion must not disable the existing non-mux path.
        yield
        return
    with tmp:
        session = _Session(tmp.name + "/s")
        token = _SCOPE.set(session)
        try:
            yield
        finally:
            _SCOPE.reset(token)
            session.close()


def run_ssh(node, operation, argv, runner, **kwargs):
    session = _SCOPE.get()
    if (session is None or node.node != "gway-001" or operation not in _READ_OPS):
        return runner(argv, **kwargs)
    return session.run(node, argv, runner, **kwargs)
