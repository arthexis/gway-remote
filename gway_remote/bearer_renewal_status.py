"""Read-only, fixed-vocabulary renewal diagnostics. Never dispatch or remove markers."""
from pathlib import Path
import os
import re
import stat
import subprocess

from .bearer_renewal_feed import valid_completion
from .bearer_renewal_probe_diagnostics import _read_private, evidence


def _marker(identity):
    if identity == "observer":
        return Path("observer/probe-gway-001.json")
    if identity == "probe":
        return Path("probe-gway-001.json")
    if identity == "execute":
        return Path("state.json")
    kind, target = identity.split(":", 1)
    if kind == "lcd":
        from .bearer_renewal_lcd import HOSTS
        if target in HOSTS:
            return Path("lcd-" + target) / "probe-gway-001.json"
    if kind == "feed":
        from .bearer_renewal_feed import NODE
        if NODE.fullmatch(target):
            return Path("feed-" + target + ".json")
    raise ValueError("unknown identity")


def _execute(state, scheduler):
    phase = state.get("phase")
    if phase in ("issuing", "sending", "blocked"):
        return {"state": "uncertain", "phase": phase, "action": "review_issuance"}
    if phase not in ("waiting", "current"):
        return {"state": "invalid", "action": "inspect_state"}
    field = "pending" if phase == "waiting" else "current"
    path = Path(state[field])
    if path != scheduler.INITIAL and not (
            path.parent == scheduler.STATE_DIR and re.fullmatch(r"bearer-[a-f0-9]{32}", path.name)):
        raise ValueError("unexpected credential location")
    try:
        token = scheduler.read_token(path)
    except (OSError, RuntimeError):
        return {"state": "unavailable", "action": "inspect_local_parent"}
    remote = scheduler.remote_status(token)
    if type(remote) is not dict or type(remote.get("found")) is not bool:
        raise ValueError("invalid remote evidence")
    if remote["found"] is False or remote.get("active") is not True:
        return {"state": "blocked", "action": "inspect_inactive_parent"}
    if type(remote.get("unified_operator")) is not bool or type(remote.get("linked")) is not bool:
        raise ValueError("missing parent evidence")
    if remote["unified_operator"] != scheduler.OPERATOR_MODE:
        return {"state": "blocked", "action": "review_operator_policy"}
    try:
        principal = scheduler.validate_renewal_parent(remote)
    except RuntimeError:
        return {"state": "blocked", "action": "inspect_parent_binding"}
    if phase == "waiting":
        if scheduler.OPERATOR_MODE and state.get("operator_principal") != principal:
            return {"state": "blocked", "action": "inspect_parent_binding"}
        return {"state": "linked" if remote["linked"] else "waiting",
                "action": "observe_scheduler" if remote["linked"] else "await_reconnect"}
    return {"state": "current", "action": "observe_scheduler"}


def status(identity, scheduler):
    """Use only validated configured selectors. Never echo state or error text."""
    try:
        root = scheduler.STATE_DIR
        path = root / _marker(identity)
        for directory in (root, path.parent):
            try:
                info = directory.lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise PermissionError("unsafe state directory")
        if identity == "probe":
            report = evidence(root)
            if report["coordinator"] == "uncertain":
                action = "review_issuance"
            elif report["parent_valid"] is None:
                action = "retry_status"
            elif (report["coordinator"] == "invalid" or not report["configured"]
                  or report["pending"] is not False or not report["parent_valid"]
                  or not report["refresh_ready"] or report["execution"] != "ok"):
                action = "inspect_probe"
            else:
                action = "observe_scheduler"
            return {**report, "action": action}
        try:
            state = _read_private(path)
        except FileNotFoundError:
            if identity != "execute":
                return {"state": "absent", "action": "inspect_state"}
            state = {"phase": "current", "current": str(scheduler.INITIAL)}
        if identity == "execute":
            return _execute(state, scheduler)
        if state.get("state") == "uncertain":
            return {"state": "uncertain", "action": "review_issuance"}
        if valid_completion(state, identity):
            return {"state": "complete", "result": state["result"],
                    "binding": "identity" if "identity" in state else "legacy_path",
                    "action": "observe_scheduler"}
        return {"state": "invalid", "action": "inspect_state"}
    except (subprocess.SubprocessError, TimeoutError):
        return {"state": "unavailable", "action": "retry_status"}
    except (OSError, ValueError, TypeError, KeyError):
        return {"state": "invalid", "action": "inspect_state"}
