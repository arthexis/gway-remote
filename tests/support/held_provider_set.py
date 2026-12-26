"""Disposable integration model only. No admission, registry defaults or live adapters."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import stat
import time

from tests.support.provider_coverage import EFFECTS, held_writers, registration_pins


ODOO_LOCAL = frozenset({
    "publish", "ansible", "prune", "gateway", "helper", "cli", "jobs",
    "units", "receipts", "artifacts", "retry", "remote_effects", "credentials",
})
ODOO_NATIVE = frozenset({"database", "filestore", "migration"})


@dataclass(frozen=True)
class OdooScope:
    """Synthetic reviewed inventory, independently sampled under exclusion."""
    selection: str
    route: str
    deployment: str
    complete: bool
    remote_upstream: bool
    local_database: bool
    local_filestore: bool

    def required(self):
        require(all(type(pin) is str and pin.strip()
                    for pin in (self.selection, self.route, self.deployment))
                and self.complete is True
                and type(self.remote_upstream) is bool
                and type(self.local_database) is bool
                and type(self.local_filestore) is bool, "unknown Odoo scope")
        if self.local_database or self.local_filestore:
            require(self.local_database and self.local_filestore, "split Odoo storage")
            return ODOO_LOCAL | ODOO_NATIVE
        require(self.remote_upstream, "unknown Odoo upstream")
        return ODOO_LOCAL


@dataclass(frozen=True)
class Owner:
    registration: str
    uid: int
    writers: frozenset
    # Each native context owns its locks once, even for many writers.
    locks: tuple  # (path, reviewed stat, READ or WRITE)
    generation: str
    odoo_scope: OdooScope | None = None


OUTSTANDING = EFFECTS | {"process", "unit_job", "populated_cgroup", "namespace_writer"}
FIELDS = {"owner", "registration", "uid", "boot", "generation", "challenge", "writers"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _held():
    """Only actual, whole-file kernel locks of the current fixture process."""
    locks = set()
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if (len(fields) == 8 and fields[1:3] == ["FLOCK", "ADVISORY"]
                and fields[4] == str(os.getpid()) and fields[6:] == ["0", "EOF"]):
            major, minor, inode = fields[5].split(":")
            locks.add((os.makedev(int(major, 16), int(minor, 16)), int(inode), fields[3]))
    return locks


def _bindings(reviewed, registry, state):
    seen = {(info.st_dev, info.st_ino) for info in (registry[1], state.lstat())}
    for owner in reviewed.values():
        require(type(owner.uid) is int and owner.uid == os.geteuid()
                and type(owner.writers) is frozenset and owner.writers
                and all(type(name) is str and name for name in owner.writers)
                and type(owner.generation) is str and owner.generation
                and type(owner.locks) is tuple and owner.locks, "incomplete owner plan")
        for path, original, mode in owner.locks:
            key = original.st_dev, original.st_ino
            require(mode in ("READ", "WRITE") and key not in seen
                    and path.is_absolute() and path.resolve(strict=True) == path
                    and path.lstat() == original and path.lstat().st_ctime_ns == original.st_ctime_ns
                    and stat.S_ISREG(original.st_mode)
                    and original.st_uid == owner.uid and original.st_nlink == 1
                    and not original.st_mode & 0o077, "unsafe or aliased binding")
            seen.add(key)


@contextmanager
def _strict(context):
    """A reader must never consume the supervisor's failure on unwind."""
    completed = False
    with context as reader:
        yield reader
        completed = True
    require(completed, "reader suppressed failure")


@contextmanager
def integrated(state, jobs, token, registry, reviewed, contexts, *, discover, boot, deadline_ns):
    """Compose trusted test contexts. Only synthetic witnesses implement all fields."""
    reviewed, contexts = dict(reviewed), dict(contexts)
    require(reviewed and reviewed.keys() == contexts.keys(), "owner coverage")
    require(type(deadline_ns) is int and 0 < deadline_ns - time.monotonic_ns() <= 30_000_000_000,
            "deadline")
    expected = {name: owner.registration for name, owner in reviewed.items()}
    pid, epoch = os.getpid(), boot()
    require(type(epoch) is str and epoch, "boot unknown")
    live = True
    readers = {}
    with held_writers(state, jobs, token, {"registry": registry}) as verify, ExitStack() as stack:
        def check():
            require(live and pid == os.getpid() and time.monotonic_ns() < deadline_ns, "expired")
            verify()
            sources = tuple(discover())
            require(len(sources) == len(expected) and registration_pins(lambda: sources) == expected,
                    "registry changed")
            require(boot() == epoch, "boot changed")
            _bindings(reviewed, registry, state)
            locks = _held()
            for info in (registry[1], state.lstat()):
                require((info.st_dev, info.st_ino, "WRITE") in locks, "outer exclusion lost")
            for name in readers:
                for _, info, mode in reviewed[name].locks:
                    require((info.st_dev, info.st_ino, mode) in locks, "provider exclusion lost")
            require(time.monotonic_ns() < deadline_ns, "expired")

        check()
        for name in sorted(reviewed):
            reader = stack.enter_context(_strict(contexts[name]()))
            require(callable(reader), "missing reader")
            readers[name] = reader
            check()

        def sample():
            nonlocal live
            try:
                check()
                for name, reader in readers.items():
                    owner = reviewed[name]
                    challenge = secrets.token_hex(32)
                    row = reader(challenge)
                    fields = FIELDS
                    if name == "odoo":
                        expected_scope = owner.odoo_scope
                        actual = row.get("scope") if type(row) is dict else None
                        require(type(expected_scope) is OdooScope and type(actual) is OdooScope
                                and actual.required() == expected_scope.required()
                                and actual == expected_scope
                                and actual.required() <= owner.writers, "Odoo scope changed")
                        fields = FIELDS | {"scope"}
                    require(type(row) is dict and row.keys() == fields
                            and row["owner"] == name and row["registration"] == owner.registration
                            and type(row["uid"]) is int and row["uid"] == owner.uid
                            and row["boot"] == epoch and row["generation"] == owner.generation
                            and row["challenge"] == challenge and type(row["writers"]) is dict
                            and row["writers"].keys() == owner.writers, "partial or stale observation")
                    for effects in row["writers"].values():
                        require(type(effects) is dict and effects.keys() == OUTSTANDING
                                and all(value is False for value in effects.values()), "pending or unknown")
                    check()
                return {"fixture_owners": len(readers), "backup_admitted": False}
            except BaseException:
                live = False
                raise

        try:
            sample()
            yield sample
            sample()
        finally:
            live = False
