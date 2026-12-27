"""Read owner-installed deployment declarations without exposing new MCP tools."""
import hashlib
import json
import os
from pathlib import Path
import socket
from types import SimpleNamespace

from .manual_deploy_policy import QUALITY_APPLICATIONS, quality_repository
from .mcp_deployment_contract import validate_deployment

SHARE = Path("/home/arthe/.local/share")
REGISTRY = Path("/etc/gway-mcp-providers")


def trusted(path, *, root=False):
    info = path.lstat()
    owners = (0,) if root else (0, os.geteuid())
    if path.is_symlink() or info.st_mode & 0o022 or info.st_uid not in owners:
        raise PermissionError("deployment_declaration_invalid")


def read_pin(application, path):
    repo = quality_repository(application, socket.gethostname()).split("/")[1]
    trusted(path.parent, root=True)
    trusted(path, root=True)
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("invalid pin")
    record = json.loads(path.read_bytes())
    if type(record) is not dict or set(record) != {"deployment", "sha256"}:
        raise ValueError("invalid declaration fields")
    pin = validate_deployment(record["deployment"])
    checkout = SHARE / repo / "checkouts" / pin["revision"]
    runner = checkout / "quality-deploy"
    if pin["checkout"] != str(checkout) or pin["runner"] != str(runner):
        raise ValueError("invalid quality path")
    for item in (runner, *runner.parents):
        trusted(item)
    if (not runner.is_file() or not os.access(runner, os.X_OK)
            or runner.stat().st_size > 65536
            or hashlib.sha256(runner.read_bytes()).hexdigest() != record["sha256"]):
        raise ValueError("invalid runner")
    return pin


def quality_sources():
    if socket.gethostname() != "gway-004":
        return
    for application in QUALITY_APPLICATIONS:
        path = REGISTRY / (application + ".deployment")
        if not os.path.lexists(path):
            continue
        try:
            pin = read_pin(application, path)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise PermissionError("deployment_declaration_invalid") from error
        yield SimpleNamespace(source_id=application, enabled=True, deployment=pin)
