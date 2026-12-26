"""Read-only, bounded deployment diagnosis for every registered target.

A missing probe is UNKNOWN, not unhealthy. This command never restarts units.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from .logs import read_log, sanitize
from .catalog_shadow import load_catalog
from .probe_registry import probe_for
from .status import status

MAX_OUTPUT = 1200


def _systemd(unit):
    if not unit:
        return {"state": "not-configured"}
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "--no-pager",
             "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,NRestarts"],
            text=True, capture_output=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"state": "unavailable"}
    if result.returncode:
        return {"state": "unavailable", "error": sanitize(result.stderr)[:200]}
    values = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            if key in {"LoadState", "ActiveState", "SubState", "Result", "ExecMainStatus", "NRestarts"}:
                values[key] = value[:100]
    return values or {"state": "unavailable"}


def classify(component, systemd):
    """Prioritized, evidence-based diagnosis; never infer installation from attempts."""
    installation = component.get("installation")
    health = component.get("health")
    attempted = component.get("attempted_sha")
    installed = component.get("installed_sha")
    if installation in {"failed", "interrupted"}:
        return "installation-failed", "Latest installation attempt did not complete successfully"
    if attempted and installed and attempted[:12].lower() != installed[:12].lower():
        return "revision-mismatch", "Installed release differs from latest attempted revision"
    if systemd.get("ActiveState") in {"failed", "activating", "deactivating", "inactive"}:
        if systemd.get("LoadState") == "loaded" and health == "unhealthy":
            return "runtime-failed", "Systemd service is not active"
    if health == "unhealthy":
        return "health-check-failed", "Configured runtime probe returned failure"
    if health == "unknown":
        return "runtime-not-verified", "Runtime probe unavailable or inconclusive"
    if health == "healthy":
        return "healthy", "Configured runtime probe passed"
    return "unknown", "Insufficient evidence"


def diagnose(name=None, *, directory=None, lines=30):
    """Return compact, sanitised diagnostics for checked catalog targets."""
    # Validate the whole reviewed catalog before status, logs or systemd I/O.
    names = {target.id for target in load_catalog().targets}
    if name is not None and name not in names:
        raise ValueError("unknown deployment target")
    if not 1 <= lines <= 100:
        raise ValueError("lines must be between 1 and 100")
    report = status() if directory is None else status(directory)
    selected = [c for c in report["components"] if name is None or c["name"] == name]
    def recent(target):
        return read_log(name=target, lines=lines) if directory is None else read_log(directory, name=target, lines=lines)

    return diagnose_snapshot({**report, "components": selected}, recent)


def diagnose_snapshot(report, recent, *, concurrent_report=False):
    """Use the same catalog-validated attempt rows and log identities as the caller."""
    findings = []
    for component in report["components"]:
        item = dict(component)
        target = item["name"]
        snippet = recent(target)
        item["recent_installer_log"] = sanitize(snippet or "")[-MAX_OUTPUT:]
        item["systemd"] = _systemd(probe_for(target).service)
        if concurrent_report and item.get("installation") == "unknown":
            item["diagnosis"] = "unknown"
            item["diagnosis_reason"] = "No terminal installer result was observed"
        else:
            item["diagnosis"], item["diagnosis_reason"] = classify(item, item["systemd"])
        findings.append(item)
    return {"schema": "gway-remote/diagnosis/v1", "node": report["node"],
            "checked_at": report["checked_at"], "components": findings}


def format_diagnosis(report):
    lines = [f"Deployment diagnosis — {report['node']}"]
    for item in report["components"]:
        lines += ["", f"{item['name']}: {item['diagnosis']}",
                  f"  installation={item['installation']} runtime={item['health']}",
                  f"  attempted={(item['attempted_sha'] or 'unknown')[:12]} installed={(item['installed_sha'] or 'unknown')[:12]}",
                  f"  systemd={json.dumps(item['systemd'], sort_keys=True)}",
                  f"  reason={item.get('diagnosis_reason', 'not available')}"]
        if item.get("error"):
            lines.append(f"  error={sanitize(str(item['error']))[:200]}")
        if item["recent_installer_log"]:
            lines.append("  installer tail (sanitized):")
            lines.extend("    " + line for line in item["recent_installer_log"].splitlines()[-10:])
    return "\n".join(lines)
