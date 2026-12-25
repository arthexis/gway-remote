"""Source-only provider evidence collector. No production adapters or admission.

The existing administrative registry authenticates registrations. An independent
review supplies pins, writer lock identities and trusted in-process readers.
The challenge detects stale samples. It does not authenticate an untrusted reader.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict
import fcntl
import os
import secrets
import stat

from gway_remote import mcp_deployment_broker as broker
from gway_remote.mcp_deployment_resolver import deployment_catalog
from gway_remote.mcp_installed_providers import discover_installed_providers


EFFECTS = frozenset(("activation", "rollback", "cleanup", "lease", "detached",
                     "pending_work", "inconsistent_source"))


def registration_pins(discover=discover_installed_providers):
    sources = tuple(discover())
    catalog = deployment_catalog(discover=lambda: sources)
    if not catalog or any(row["status"] not in ("declared", "no_declaration") for row in catalog):
        raise ValueError("incomplete provider registry")
    # Include providers without a deployment declaration. No declaration
    # is not proof that a provider has no writers. Bind BOTH revisions.
    return {source.source_id: broker._declaration_digest(asdict(source)) for source in sources}


@contextmanager
def held_writers(state, jobs, token, expected):
    """Hold every reviewed writer inode throughout sampling and caller use."""
    if not expected or jobs.maintenance_gate_idle(token) is not True:
        raise ValueError("missing scope")
    bindings = dict(expected)
    with ExitStack() as stack:
        directory = stack.enter_context(broker._transition_scope(state, exclusive=True))
        held = {}
        for key, (path, original) in sorted(bindings.items()):
            if not path.is_absolute() or path.resolve(strict=True) != path:
                raise ValueError("noncanonical lock")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077
                    or not os.path.samestat(info, original)
                    or any(os.path.samestat(info, os.fstat(other)) for other in held.values())):
                raise ValueError("unsafe or duplicate lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held[key] = fd

        def verify():
            directory()
            if jobs.maintenance_gate_idle(token) is not True or os.path.lexists(state / broker.PENDING):
                raise ValueError("gate lost or cleanup pending")
            for key, fd in held.items():
                path, original = bindings[key]
                if (not os.path.samestat(original, os.fstat(fd))
                        or path.resolve(strict=True) != path or path.lstat() != original):
                    raise ValueError("writer identity changed")

        verify()
        yield verify
        verify()


@contextmanager
def collect(state, jobs, token, pins, writers, readers, *, discover=discover_installed_providers):
    """Only fixed reviewed reader functions can observe owner-specific effects.

    Each reader must enumerate its own writers independently. Never pass
    expected writer names to it. No command, reader or lock path is selected
    via a provider manifest. An empty result is never a certificate.
    """
    pins, writers, readers = dict(pins), dict(writers), dict(readers)
    if (not pins or pins.keys() != readers.keys()
            or {owner for owner, writer in writers} != pins.keys()
            or any(not callable(reader) for reader in readers.values())):
        raise ValueError("owner coverage missing")
    with held_writers(state, jobs, token, writers) as verify:
        def bound():
            verify()
            if registration_pins(discover) != pins:
                raise ValueError("registration changed")

        def sample():
            bound()
            for owner in sorted(pins):
                challenge = secrets.token_hex(32)
                row = readers[owner](challenge)
                names = {writer for source, writer in writers if source == owner}
                if (type(row) is not dict or set(row) != {"owner", "registration", "challenge", "writers"}
                        or row["owner"] != owner or row["registration"] != pins[owner]
                        or row["challenge"] != challenge or type(row["writers"]) is not dict
                        or row["writers"].keys() != names):
                    raise ValueError("unbound owner observation")
                for effects in row["writers"].values():
                    if (type(effects) is not dict or effects.keys() != EFFECTS
                            or any(value is not False for value in effects.values())):
                        raise ValueError("unknown or pending owner effect")
                bound()
            return {"owners": len(pins), "writers": len(writers), "backup_admitted": False}

        sample()
        yield sample
        sample()
