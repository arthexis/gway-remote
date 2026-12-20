"""Root-controlled node execution identity and per-account runtime selection.

The MCP caller cannot choose the operating-system identity. Ansible provisions
the sole identity choice; missing configuration preserves legacy gway-exec.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import re
import stat

IDENTITY_CONFIG = Path("/etc/gway-remote/executor-identity.json")
DEFAULT_USER = "gway-exec"
DEFAULT_STATE_DIR = Path("/var/lib/gway-exec")
OPERATOR_AGENT = Path("/run/bastion-ssh/agent.sock")
COMMON_PATH = "/usr/local/libexec/gway-remote-tools:/usr/local/bin:/usr/bin:/bin"
ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")


def validated_account(user):
    if type(user) is not str or not ACCOUNT_RE.fullmatch(user):
        raise PermissionError("invalid executor account")
    try:
        account = pwd.getpwnam(user)
    except KeyError as exc:
        raise PermissionError("executor account missing") from exc
    if account.pw_uid == 0 or account.pw_name != user or user == "gway-relay":
        raise PermissionError("root/transport/ambiguous executor denied")
    return account


def executor_path(user):
    account = validated_account(user)
    if user == DEFAULT_USER:
        return COMMON_PATH
    return account.pw_dir + "/.local/bin:" + account.pw_dir + "/.local/libexec:/usr/local/sbin:" + COMMON_PATH




def selected_user(path=IDENTITY_CONFIG, *, hostname=None):
    """Fail closed for invalid, writable or unexpected root-managed identity."""
    config = Path(path)
    try:
        info = config.lstat()
    except FileNotFoundError:
        return DEFAULT_USER
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022):
        raise PermissionError("unsafe executor identity configuration")
    with config.open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if type(payload) is not dict or set(payload) != {"user"}:
        raise ValueError("invalid executor identity configuration")
    user = payload["user"]
    validated_account(user)
    return user


def required_selected_user(path=IDENTITY_CONFIG):
    """Read explicit protected policy for deployment verification, no fallback.

    Missing policy must force provisioning instead of certifying a legacy
    receiver. Runtime selected_user retains its existing compatibility behavior.
    """
    config = Path(path)
    directory = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe executor identity directory")
        fd = os.open(config.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise PermissionError("unsafe executor identity policy")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(1025)
            if len(raw) > 1024:
                raise ValueError("oversized executor identity policy")
            payload = json.loads(raw)
            if type(payload) is not dict or set(payload) != {"user"}:
                raise ValueError("invalid executor identity policy")
            return validated_account(payload["user"]).pw_name
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def state_dir(user):
    if user == DEFAULT_USER:
        return DEFAULT_STATE_DIR
    if type(user) is str and ACCOUNT_RE.fullmatch(user) and user != "root":
        return Path("/var/lib/gway-remote-exec-" + user)
    raise ValueError("unknown executor identity")


def command_environment(user=None):
    """Construct a minimal identity-specific child environment, no inherited secrets."""
    user = selected_user() if user is None else user
    account = validated_account(user)
    if os.geteuid() != account.pw_uid:
        raise PermissionError("incorrect executor effective identity")
    env = {"PATH": executor_path(user),
           "HOME": account.pw_dir, "USER": user, "LOGNAME": user,
           "LANG": "C.UTF-8"}
    if user != DEFAULT_USER:
        # Expose only a fixed, private Bastion socket owned by the selected UID;
        # never inherit SSH_AUTH_SOCK or share it with the legacy gway-exec UID.
        try:
            info = OPERATOR_AGENT.lstat()
            if (stat.S_ISSOCK(info.st_mode) and info.st_uid == account.pw_uid
                    and not info.st_mode & 0o077):
                env["SSH_AUTH_SOCK"] = str(OPERATOR_AGENT)
        except FileNotFoundError:
            pass
    return env


def require_account(user=None):
    """Only the root-configured per-node account may run the protocol."""
    chosen = selected_user()
    if user is not None and user != chosen:
        raise PermissionError("executor identity mismatch")
    if os.geteuid() != pwd.getpwnam(chosen).pw_uid:
        raise PermissionError("executor effective user mismatch")


def read_identity_transition(path, *, expected_uid=0):
    """Read a protected transition journal without acquiring or changing fences."""
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=expected_uid or info.st_mode&0o077 or info.st_size>4096:
            raise PermissionError("unsafe identity transition journal")
        data=json.load(stream)
    if (type(data) is not dict or set(data)!={"previous","target","token","phase","selected"}
            or data["phase"] not in ("pending","complete","rolled_back")
            or not isinstance(data["token"],str) or not re.fullmatch("[0-9a-f]{32}",data["token"])
            or data["selected"] not in (data["previous"],data["target"])
            or data["previous"]==data["target"]):
        raise ValueError("invalid identity transition journal")
    for user in (data["previous"],data["target"]):
        validated_account(user)
    return data

