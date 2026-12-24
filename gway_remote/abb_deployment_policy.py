"""Explicit, root-owned ABB deployment-only opt-in (no provider federation)."""
import json
import os
import re
import stat
from pathlib import Path

from .mcp_deployment_contract import validate_deployment

POLICY = Path("/etc/gway-remote/abb-deployments.json")
ROOT = Path("/opt/gway-abb-deploy")
APPLICATIONS = {"arthexis": "arthexis", "ocpp_reports": "ocpp-reports"}
MAX_BYTES = 4096


def _root_owned(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("deployment_declaration_invalid")
    return info


def _read_policy(path=POLICY):
    path = Path(path)
    try:
        for parent in reversed(path.parents):
            _root_owned(parent, directory=True)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        raise PermissionError("deployment_declaration_invalid") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > MAX_BYTES):
            raise PermissionError("deployment_declaration_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise PermissionError("deployment_declaration_invalid")
        data = json.loads(raw, object_pairs_hook=_unique)
        if (type(data) is not dict or set(data) != {"schema", "applications"}
                or type(data["schema"]) is not int or data["schema"] != 1
                or type(data["applications"]) is not dict):
            raise ValueError("invalid policy")
        applications = data["applications"]
        if any(app not in APPLICATIONS or type(sha) is not str
               or not re.fullmatch(r"[a-f0-9]{40}", sha)
               for app, sha in applications.items()):
            raise ValueError("invalid policy applications")
        return applications
    except (OSError, ValueError, TypeError, KeyError):
        raise PermissionError("deployment_declaration_invalid") from None
    finally:
        os.close(fd)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _declaration(application, revision, root=ROOT):
    checkout = Path(root) / APPLICATIONS[application] / revision
    runner = checkout / "deploy.sh"
    # A revision-specific, administrator-owned runner must already be staged.
    # Do not advertise an unprovisioned or operator-writable recipe.
    for parent in reversed(runner.parents):
        _root_owned(parent, directory=True)
    if not _root_owned(runner).st_mode & 0o111:
        raise PermissionError("deployment_declaration_invalid")
    return validate_deployment({"schema": 1, "checkout": str(checkout),
                                "runner": str(runner), "revision": revision})


def resolve(application, *, read=_read_policy, declare=_declaration):
    if application not in APPLICATIONS:
        raise PermissionError("deployment_permission_denied")
    policy = read()
    if application not in policy:
        raise PermissionError("deployment_not_enabled")
    try:
        return declare(application, policy[application])
    except (OSError, ValueError, TypeError, KeyError):
        raise PermissionError("deployment_declaration_invalid") from None


def catalog(*, read=_read_policy, declare=_declaration):
    policy = read()
    rows = []
    for app in sorted(APPLICATIONS):
        revision = None
        status = "not_enabled"
        if app in policy:
            try:
                revision = declare(app, policy[app])["revision"]
                status = "declared"
            except (OSError, ValueError, TypeError, KeyError):
                status = "declaration_invalid"
        rows.append({"application": app,
                     "alias": "ocpp-reports" if app == "ocpp_reports" else None,
                     "revision": revision, "status": status})
    return rows
