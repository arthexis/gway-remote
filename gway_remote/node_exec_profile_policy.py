"""Independent root-controlled opt-in for experimental execution profiles.

No policy is installed by this feature. A missing policy denies all profiles.
The same format is evaluated independently at Watchtower and the target node.
"""
import json
import os
from pathlib import Path
import stat

from .node_exec_contract import (PROFILE_POLICY, EXPERIMENTAL_RUNTIME_PROFILES,
                                 experimental_runtime_seconds, RELAY_ONLY_NODE,
                                 validate_command)


def allowed_profiles(node, *, path=None):
    validate_command(node, "true")
    if node == RELAY_ONLY_NODE:
        return {}
    p = Path(PROFILE_POLICY if path is None else path)
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > 8192):
            raise PermissionError("untrusted runtime profile policy")
        raw = stream.read(8193)
        if len(raw) > 8192:
            raise PermissionError("oversized runtime profile policy")
    policy = json.loads(raw)
    if type(policy) is not dict or set(policy) != {"nodes"} or type(policy["nodes"]) is not dict:
        raise ValueError("invalid runtime profile policy")
    if len(policy["nodes"]) > 32:
        raise ValueError("too many runtime profile policy nodes")
    for name, profiles in policy["nodes"].items():
        validate_command(name, "true")
        if name == RELAY_ONLY_NODE or type(profiles) is not list or len(profiles) > 2:
            raise ValueError("invalid runtime profile policy entry")
        for profile in profiles:
            experimental_runtime_seconds(profile)
        if len(set(profiles)) != len(profiles):
            raise ValueError("duplicate runtime profile")
    return {p: EXPERIMENTAL_RUNTIME_PROFILES[p] for p in policy["nodes"].get(node, [])}
