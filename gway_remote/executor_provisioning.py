"""Ordinary receiver provisioning: select once, never migrate a live identity."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import pwd
import stat

from gway_remote.node_exec_identity import DEFAULT_USER, read_identity_transition
from gway_remote.wireguard_satellite import (
    EXECUTOR_POLICY, persist_executor_user, read_executor_policy, select_executor_user,
)

LEGACY_STATE = Path("/var/lib/gway-exec")
RELAY_SSH = Path("/etc/ssh/sshd_config.d/40-gway-exec-relay.conf")
RELAY_SUDO = Path("/etc/sudoers.d/gway-exec-relay")
JOURNAL = ".executor-identity-transition.json"


def _legacy_account_exists():
    try:
        pwd.getpwnam(DEFAULT_USER)
    except KeyError:
        return False
    return True


def _root_exists(root):
    if not root.is_absolute():
        raise PermissionError("installation root must be absolute")
    try:
        info = root.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("unsafe installation root")
    return True


def _verify_journal(root, selected, existing):
    if _root_exists(root):
        record = read_identity_transition(root / JOURNAL)
        if record is not None and (
            record["phase"] == "pending" or existing is None
            or record["selected"] != selected
            or record["selected"] != (
                record["target"] if record["phase"] == "complete" else record["previous"]
            )
        ):
            raise PermissionError("identity transition requires explicit recovery")


def _legacy_evidence():
    return any(os.path.lexists(path) for path in (LEGACY_STATE, RELAY_SSH, RELAY_SUDO))


def _verify_unbound(root, selected):
    # A missing policy on a previously installed receiver is not proof of a
    # fresh install. Never infer another operator or inherit an orphan ledger.
    if selected != DEFAULT_USER and (
        _legacy_evidence() or os.path.lexists(root / "gway_remote")
        or os.path.lexists(root / ".executor-update.json")
    ):
        raise PermissionError("unbound existing receiver requires explicit identity review")


def _read_policy():
    current = read_executor_policy(EXECUTOR_POLICY)
    if current is not None and stat.S_IMODE(EXECUTOR_POLICY.lstat().st_mode) not in (0o600, 0o644):
        raise PermissionError("unsafe identity policy mode")
    return current


def plan(root, installer, override):
    """Return a read-only provisioning plan; existing policy always wins."""
    _root_exists(root)
    existing = _read_policy()
    selected = select_executor_user(installer, override, existing=existing,
                                    legacy=existing is None and _legacy_evidence())
    _verify_journal(root, selected, existing)
    if existing is None:
        _verify_unbound(root, selected)
    legacy_account = _legacy_account_exists()
    if not legacy_account and os.path.lexists(LEGACY_STATE):
        raise PermissionError("legacy storage without its account requires review")
    ssh, sudo = (os.path.lexists(path) for path in (RELAY_SSH, RELAY_SUDO))
    if ssh != sudo:
        raise PermissionError("incomplete restricted relay")
    return {"user": selected, "existing": existing is not None,
            "legacy_required": selected == DEFAULT_USER or legacy_account,
            "relay_present": ssh}


def bind(root, selection):
    """Bind only a previously unbound identity; never overwrite policy.

    Revalidate the plan's assumptions under the existing package/cutover lock.
    This is not a second identity selection, nor a ledger migration.
    """
    if not _root_exists(root):
        raise PermissionError("installation root missing")
    fd = os.open(root / ".package-install.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError("unsafe package lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = _read_policy()
        user = selection["user"]
        if current != (user if selection["existing"] else None):
            raise PermissionError("executor selection changed since preflight")
        _verify_journal(root, user, current)
        if current is not None:
            return False
        _verify_unbound(root, user)
        return persist_executor_user(user, policy=EXECUTOR_POLICY)
    finally:
        os.close(fd)


def verify(root, user):
    if _read_policy() != user:
        raise PermissionError("selected executor policy changed")
    _verify_journal(root, user, user)
