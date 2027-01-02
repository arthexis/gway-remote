"""Opt-in adapter for one trusted Arthexis activation. No service or dispatch."""
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import fcntl
import os
import secrets
import stat
import sqlite3
import array
import socket
import struct

from . import arthexis_content as content
from .arthexis_supervisor import Supervisor

require = content.require


def _trusted(fd, uid, private=False):
    info = os.fstat(fd)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and info.st_nlink
            and not info.st_mode & (0o077 if private else 0o022))
    return info.st_dev, info.st_ino


@contextmanager
def directory(parent, name, uid, *, create=False, private=False):
    """Walk from a trusted, pinned anchor. Allow child writes but never rebinding."""
    require(name not in ("", ".", "..") and "/" not in name)
    _trusted(parent, uid)
    if create:
        os.mkdir(name, mode=0o700, dir_fd=parent)
        os.fsync(parent)
    fd = os.open(name, content.FLAGS | os.O_DIRECTORY, dir_fd=parent)
    try:
        original = _trusted(fd, uid, private)
        require(content.mount(fd) == content.mount(parent))

        def check():
            _trusted(parent, uid)
            require(_trusted(fd, uid, private) == original and os.path.samestat(
                os.fstat(fd), os.stat(name, dir_fd=parent, follow_symlinks=False)))

        check()
        yield fd, check
        check()
    finally:
        os.close(fd)


@contextmanager
def provision(anchor, pin, *, uid=0, ancestors=()):
    """Fresh request namespace only. No reopen, key import or recovery path."""
    pin.fields()
    _trusted(anchor, uid)
    with ExitStack() as stack:
        checks = []
        for name in ancestors:
            anchor, check = stack.enter_context(directory(anchor, name, uid))
            checks.append(check)
        _trusted(anchor, uid, True)

        def child(parent, name):
            return stack.enter_context(directory(parent, name, uid, create=True, private=True))

        vault, check_vault = child(anchor, pin.request_id)
        store, check_store = child(vault, "content")
        journal, check_journal = child(vault, "journal")
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
        fd = os.open("key", flags, 0o400, dir_fd=vault)
        try:
            require(os.write(fd, key) == 32)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(vault)
        original = content.identity(os.stat("key", dir_fd=vault, follow_symlinks=False))

        def validate():
            for check in checks:
                check()
            _trusted(anchor, uid, True)
            check_vault()
            check_store()
            check_journal()
            require(content.identity(os.stat("key", dir_fd=vault, follow_symlinks=False)) == original
                    and secrets.compare_digest(content.read(vault, "key", uid, limit=32), key))

        validate()
        yield store, journal, key, validate
        validate()


@contextmanager
def borrow(channel, *, pid, uid, request_id, role):
    """Receive one lock from a pinned live child on a private, preconfigured socketpair."""
    require(type(pid) is int and pid > 0 and role in ("reconcile", "deploy"))
    require(channel.family == socket.AF_UNIX and channel.type == socket.SOCK_SEQPACKET
            and channel.getsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED) == 1
            and channel.gettimeout() is not None)
    label = f"arthexis/v1/{request_id}/{role}".encode("ascii")
    space = socket.CMSG_SPACE(struct.calcsize("3i")) + socket.CMSG_SPACE(struct.calcsize("i"))
    data, controls, flags, _ = channel.recvmsg(len(label) + 1, space, socket.MSG_CMSG_CLOEXEC)
    with ExitStack() as stack:
        descriptors = []
        credentials = []
        for level, kind, value in controls:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds = array.array("i")
                fds.frombytes(value)
                for fd in fds:
                    stack.callback(os.close, fd)
                    descriptors.append(fd)
            elif level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS:
                credentials.append(value)
        require(not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) and data == label
                and len(controls) == 2 and len(descriptors) == len(credentials) == 1
                and struct.unpack("3i", credentials[0])[:2] == (pid, uid))
        yield descriptors[0]


@contextmanager
def continuous(evidence, root, vault, jobs, owner_fds):
    """Retain both open descriptions until cleanup, finish and readback are complete."""
    require(len(owner_fds) == 2 and not evidence.retained)
    with ExitStack() as stack:
        held = []
        probes = []
        names = ("arthexis-main-reconcile.lock", "ocpp-abb-1-deploy.lock")
        for name, fd in zip(names, owner_fds, strict=True):
            probe = stack.enter_context(content.opened(evidence.locks, name,
                                                       evidence.operator_uid, private=True))
            duplicate = os.dup(fd)
            stack.callback(os.close, duplicate)
            held.append(duplicate)
            probes.append((probe, duplicate))
        content.verify_owners(probes)
        session = Activation(replace(evidence, retained=tuple(held)), root, vault, jobs)
        try:
            yield session
            content.verify_owners(probes)
        finally:
            session._phase = "quarantined"


class Activation:
    """The same trusted owner must span the worker and post-cleanup phases."""

    def __init__(self, evidence, root, vault, jobs):
        store, journal, key, validate = vault
        require(store == evidence.store)
        self._e = evidence
        self._root = root
        self._jobs = jobs
        self._vault = validate
        self._supervisor = Supervisor(evidence, journal, key)
        self._phase = "new"
        self._validate()

    def _validate(self):
        self._vault()
        _trusted(self._root, self._e.owner_uid)
        require(os.path.samestat(os.fstat(self._e.releases),
                                 os.stat("releases", dir_fd=self._root, follow_symlinks=False)))
        self._e.validate()

    def _active(self):
        self._validate()
        try:
            os.stat(".activation-pending", dir_fd=self._root, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("activation incomplete")
        pointer = os.stat("current", dir_fd=self._root, follow_symlinks=False)
        require(stat.S_ISLNK(pointer.st_mode) and pointer.st_uid == self._e.owner_uid)
        target = os.readlink("current", dir_fd=self._root)
        root = os.readlink(f"/proc/self/fd/{self._root}")
        require(target == os.path.join(root, "releases", self._e.pin.revision, "source"))
        return content.identity(pointer)

    @contextmanager
    def new_release(self, *, owner_fds=None):
        """Acquire the owner locks or verify both borrowed open file descriptions."""
        require(self._phase == "new")
        if self._e.retained:
            require(owner_fds is None)
            owner_fds = self._e.retained
        self._phase = "quarantined"
        self._validate()
        with ExitStack() as stack:
            names = ("arthexis-main-reconcile.lock", "ocpp-abb-1-deploy.lock")
            require(owner_fds is None or len(owner_fds) == len(names))
            borrowed = []

            def verify():
                content.verify_owners(borrowed)

            for index, name in enumerate(names):
                fd = stack.enter_context(content.opened(self._e.locks, name,
                                                        self._e.operator_uid, private=True))
                if owner_fds is None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    held = os.dup(owner_fds[index])
                    stack.callback(os.close, held)
                    borrowed.append((fd, held))
            verify()
            self._supervisor.begin_new()
            yield
            verify()
            self._pointer = self._active()
            self._supervisor.capture_new()
            verify()
            require(self._active() == self._pointer)
        self._phase = "captured"

    def _inspect(self, finish):
        from gway_remote import mcp_deployment_broker as broker

        expected = "captured" if finish else "confirmed"
        previous, self._phase = self._phase, "quarantined"
        require(previous == expected)
        # BEGIN IMMEDIATE bars accept(). The supervisor independently takes the
        # owner, transition, provider and worker locks during its snapshots.
        with broker._admission(self._jobs), content.opened(
                self._root, ".activation.lock", self._e.owner_uid, private=True) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(self._active() == self._pointer)
            if finish:
                self._supervisor.finish()
            require(self._supervisor.observe() == "match")
            require(self._active() == self._pointer)
        self._phase = "confirmed"
        return "match"

    def finish(self):
        return self._inspect(True)

    def observe(self):
        try:
            return self._inspect(False)
        except (ValueError, OSError, RuntimeError, sqlite3.Error):
            return "unknown"
