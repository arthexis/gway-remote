"""Opt-in Linux content supervisor. No daemon, deployment or recovery entry point."""
from contextlib import contextmanager
import fcntl
import hmac
import os
import secrets
import stat
import threading

from . import arthexis_content as content

require = content.require
SCHEMA = "arthexis-supervisor/v1"


@contextmanager
def _handoff(witness):
    require(type(witness) is bytes and len(witness) == 32)
    fd = os.memfd_create("arthexis-observation", os.MFD_ALLOW_SEALING | os.MFD_CLOEXEC)
    try:
        require(os.write(fd, witness) == 32)
        # Linux UAPI F_ADD_SEALS, SEAL | SHRINK | GROW | WRITE
        fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", 1033), 0x000F)
        require(content.supervisor_witness(fd) == witness)
        yield fd
    finally:
        os.close(fd)


class Supervisor:
    """One live instance per new installation. Caller retains trusted descriptors."""

    def __init__(self, evidence, journal, key):
        require(type(key) is bytes and len(key) == 32)
        self._key = key
        self._e = evidence
        self._dir = journal
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._phase = "new"
        self._witness = None
        self._pin = evidence.pin.fields()
        self._rid = evidence.pin.request_id
        self._attempt = secrets.token_hex(32)
        self._files = {}
        self._roots = self._validate()

    def _validate(self):
        e = self._e
        e.validate()
        require(e.pin.fields() == self._pin and os.getpid() == self._pid)
        info = os.fstat(self._dir)
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == e.owner_uid
                and not info.st_mode & 0o077 and info.st_nlink > 0)
        roots = tuple((s.st_dev, s.st_ino) for s in map(
            os.fstat, (e.releases, e.broker, e.locks, e.store, self._dir)))
        require(len(set(roots)) == 5)
        return roots

    @contextmanager
    def _step(self, phase, next_phase):
        require(os.getpid() == self._pid)
        with self._lock:
            old = self._phase
            self._phase = "quarantined"
            try:
                require(old == phase and self._validate() == self._roots)
                yield
                require(self._validate() == self._roots)
                self._phase = next_phase
            finally:
                if self._phase != "confirmed":
                    self._witness = None

    def _signed(self, event, **fields):
        payload = dict(schema=SCHEMA, event=event, binding=self._pin,
                       attempt=self._attempt, **fields)
        tag = hmac.digest(self._key, content.canonical(payload), "sha256").hex()
        return dict(payload=payload, hmac_sha256=tag)

    def _journal(self, *, completed=False):
        expected = {self._rid + ".attempt": self._start}
        if completed:
            expected[self._rid + ".completion"] = self._end
        with content.opened(self._dir, ".", self._e.owner_uid, directory=True, private=True) as fd:
            require({n for n in os.listdir(fd) if n.startswith(self._rid + ".")} == set(expected))
            for name, record in expected.items():
                info = content.identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
                require(self._files.setdefault(name, info) == info)
                raw = content.read(fd, name, self._e.owner_uid)
                require(hmac.compare_digest(raw, content.canonical(record)))

    def _digest(self, suffix):
        return content.sha(content.read(self._e.store, self._rid + suffix, self._e.owner_uid))

    def begin_new(self):
        """Inside the existing activation locks, before creating any release."""
        with self._step("new", "started"):
            require(not any(n.startswith(self._rid + ".") for n in os.listdir(self._dir)))
            self._start = self._signed("attempt")
            content.publish(self._dir, self._rid + ".attempt", self._start)
            self._journal()
            self._e.begin_new()
            self._intent = self._digest(".intent")

    def capture_new(self):
        with self._step("started", "captured"):
            self._journal()
            require(self._digest(".intent") == self._intent)
            self._e.capture_new()
            self._candidate = self._digest(".candidate")

    def _check(self, witness, *, publish=False):
        e = self._e
        with e.snapshot() as (state, listing):
            matched, seal, records = e._inspect(state, listing, witness=witness)
            require(matched and seal["intent_sha256"] == self._intent
                    and seal["candidate_sha256"] == self._candidate)
            record = self._signed("completion", attempt_sha256=content.sha(content.canonical(self._start)),
                                intent_sha256=self._intent, candidate_sha256=self._candidate,
                                receipt_sha256=seal["receipt_sha256"], seal_sha256=self._digest(".seal"),
                                commit_sha256=self._digest(".commit"), witness_sha256=content.sha(witness))
            if publish:
                self._end = record
                content.publish(self._dir, self._rid + ".completion", record)
                self._journal(completed=True)
                require(e._inspect(state, listing, witness=witness) == (True, seal, records))
            return record

    def finish(self):
        """After release of activation locks and successful broker cleanup."""
        with self._step("captured", "confirmed"):
            self._journal()
            require(self._digest(".intent") == self._intent
                    and self._digest(".candidate") == self._candidate)
            witness = self._e.finalize()
            self._check(witness, publish=True)
            self._witness = witness

    def observe(self):
        """No exported capability. Any uncertainty permanently closes this session."""
        try:
            with self._step("confirmed", "confirmed"):
                self._journal(completed=True)
                require(self._check(self._witness) == self._end)
                with _handoff(self._witness) as fd:
                    result = self._e.observe(content.supervisor_witness(fd))
                    require(result == "match")
                self._journal(completed=True)
            return result
        except (OSError, ValueError, TypeError, KeyError, StopIteration,
                AttributeError, RecursionError, OverflowError):
            return "unknown"
