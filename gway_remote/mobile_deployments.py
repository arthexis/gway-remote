"""Mobile deployment contracts: read-only M1, no workflow dispatch."""
from __future__ import annotations

import re
import socket
import subprocess

from .attempts import read_attempts
from .controller_release import controller_evidence
from .reconcile import TARGETS
from .status import installed_revision
from .target_export import export_targets

TARGET_NAMES = frozenset(name for name, _ in TARGETS)
STATES = frozenset({"requested", "unconfirmed", "queued", "running", "installed",
                    "staged", "failed", "blocked", "unknown"})


def validate_selection(arguments):
    """Strictly validate an explicit manual request, without performing it."""
    if type(arguments) is not dict or set(arguments) != {"target"}:
        raise ValueError("invalid_deployment_arguments")
    target = arguments["target"]
    if type(target) is not str or target not in TARGET_NAMES | {"all"}:
        raise ValueError("invalid_deployment_target")
    return {"target": target, "valid": True, "dispatch_enabled": True,
            "confirmation_required": True, "ci_required": True}


def overview(arguments, *, attempts_reader=read_attempts, revision_reader=installed_revision,
             controller_reader=controller_evidence):
    if type(arguments) is not dict or arguments:
        raise ValueError("invalid_deployment_arguments")
    attempts = attempts_reader()
    targets = export_targets()["targets"]
    return {
        "schema": 1,
        "controller": controller_reader(),
        "targets": [{
            "name": entry["name"], "repository": entry["repository"],
            "installed_sha": revision_reader(entry["name"]),
            "last_attempt": {
                "sha": attempts[entry["name"]].get("sha"),
                "status": attempts[entry["name"]].get("status"),
                "at": attempts[entry["name"]].get("at"),
            } if entry["name"] in attempts else None,
        } for entry in targets],
        "all_supported": True,
        "dispatch_enabled": False,
    }


def progress(arguments):
    """M1 response shape; run tracking is introduced in M2/M3."""
    if type(arguments) is not dict or arguments:
        raise ValueError("invalid_deployment_arguments")
    return {"schema": 1, "run_id": None, "state": "unknown",
            "repositories": [], "events": [], "resumable": False}

def _automatic_watch_active():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "gway-remote-watch.timer"],
                              timeout=3, check=False, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def destination_view(arguments, permission="read", *, host=socket.gethostname,
                     revision=installed_revision, auto_active=_automatic_watch_active, client=None):
    """Local appliance workflow only: do not confuse enrollment with permission."""
    from .deployment_policy import require_local_deployment
    from .github_state import GitHub
    if type(arguments) is not dict or set(arguments) != {"target"}:
        raise ValueError("invalid_deployment_arguments")
    target = arguments["target"]
    entries = {entry["name"]: entry["repository"] for entry in export_targets()["targets"]}
    if type(target) is not str or target not in entries:
        raise ValueError("invalid_deployment_target")
    repository = entries[target]
    node = host().split(".", 1)[0]
    rows = []
    if node == "gway-001":
        installed = revision(target)
        try:
            admitted = target in require_local_deployment(target, hostname=node)
        except RuntimeError:
            admitted = False
        if admitted:
            rows.append({"node": node, "installed_sha": installed,
                         "automatic": bool(installed and auto_active()),
                         "eligible": permission == "execute"})
    available, updated_at = None, None
    try:
        head = (client or GitHub()).get(f"repos/{repository}/commits/main")
        sha = head.get("sha")
        if isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha):
            available = sha
            stamp = ((head.get("commit") or {}).get("committer") or {}).get("date")
            if isinstance(stamp, str) and re.fullmatch(r"[0-9T:Z+.-]{10,40}", stamp):
                updated_at = stamp
    except (OSError, ValueError, TypeError, AttributeError):
        pass  # no available revision is better than copying installation evidence
    return {"target": target, "repository": repository, "available_sha": available,
            "updated_at": updated_at, "nodes": rows}
