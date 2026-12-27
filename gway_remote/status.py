"""Read-only appliance installation and runtime health report."""
from datetime import datetime, timezone
import json
import platform
import logging
from pathlib import Path
import re
import subprocess
from time import perf_counter_ns

_LOG = logging.getLogger(__name__)

from .attempts import DEFAULT_DIR, read_attempts
from .health import component_health, quick_component_check
from .catalog_shadow import load_catalog
from .probe_registry import probe_for
from .bastion_status import read_bastion_evidence
from .deployment_evidence import adapt_component
from .local_status_snapshot import publish as publish_local_status
from .power_status import probe as power_probe, format_power
from .watchdog import inspect as watchdog_inspect, format_watchdog


def kiosk_activation_evidence(installed_sha):
    """Corroborate AP Kiosk only with its independently installed read-only checker."""
    if not isinstance(installed_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", installed_sha):
        return False
    try:
        result = subprocess.run(
            ["/usr/local/libexec/gway-kiosk-verify-activation"],
            capture_output=True, text=True, timeout=3, check=False)
        if result.returncode != 0:
            return False
        payload = json.loads(result.stdout)
        return (isinstance(payload, dict)
                and set(payload) == {"activation_verified"}
                and payload["activation_verified"] is True
                and installed_revision("gway-ap-kiosk") == installed_sha)
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
        return False


def installed_revision(name):
    """Read a registered active release, never infer from deployment attempts."""
    if name == "gway-bastion":
        return read_bastion_evidence()["activated_sha"]
    spec = probe_for(name)
    if spec.revision_file:
        evidence = Path(spec.revision_file)
        try:
            if evidence.is_symlink() or not evidence.is_file():
                return None
            candidate = evidence.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        return candidate if re.fullmatch(r"[0-9a-f]{40}", candidate) else None
    if spec.revision_from_executable and spec.executable:
        link = Path.home() / spec.executable
        if not link.is_symlink():
            return None
        try:
            resolved = link.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        for parent in resolved.parents:
            if parent.parent.name != "releases":
                continue
            if re.fullmatch(r"[0-9a-f]{40}", parent.name):
                return parent.name
            # Reports uses immutable "<full SHA>-pkg" releases under /opt.
            # Do not widen the accepted shape for any other provider or root.
            if name == "ocpp-reports" and parent.parent == Path("/opt/ocpp-reports/releases"):
                match = re.fullmatch(r"([0-9a-f]{40})-pkg", parent.name)
                if match and resolved == parent / "venv/bin/ocpp-reports":
                    return match.group(1)
        return None
    if not spec.release or not spec.revision_pattern:
        return None
    link = Path.home() / spec.release
    if not link.is_symlink():
        return None
    try:
        candidate = link.resolve(strict=True).name
    except (OSError, RuntimeError):
        return None
    return candidate if re.fullmatch(spec.revision_pattern, candidate) else None

def activated_timestamp(name, revision):
    """Best available activation time from the verified active release pointer.

    Never use an attempt timestamp or the release directory creation time.
    A pointer's own mtime records when that pointer was last installed.
    """
    if not revision:
        return None
    spec = probe_for(name)
    if spec.revision_from_executable and spec.executable:
        pointer = Path.home() / spec.executable
    elif spec.release:
        pointer = Path.home() / spec.release
    else:
        return None
    try:
        if not pointer.is_symlink():
            return None
        return datetime.fromtimestamp(pointer.lstat().st_mtime, timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def status(directory=DEFAULT_DIR, probe=component_health, *, depth="deep", for_report=False):
    if depth not in ("deep", "quick"):
        raise ValueError("invalid_status_depth")
    """Never deploy, restart services, or infer installed SHA from an attempt."""
    # Validate exactly one ordered metadata snapshot before journal or probes.
    # Catalog failure must not silently fall back to the legacy registry.
    target_names = tuple(target.id for target in load_catalog().targets)
    started_ns = perf_counter_ns()
    try:
        attempts = read_attempts(directory)
        journal_error = None
    except (OSError, ValueError, UnicodeError, TypeError) as exc:
        attempts = {}
        journal_error = str(exc)
    journal_ms = (perf_counter_ns() - started_ns) / 1_000_000
    components = []
    probe_durations = {}
    initial_revisions = {}
    for name in target_names:
        entry = attempts.get(name)
        if journal_error:
            installation, sha, at, error, log = "unknown", None, None, journal_error, None
        elif entry is None:
            installation, sha, at, error, log = "never-attempted", None, None, None, None
        else:
            raw = entry.get("status")
            installation = ("interrupted" if raw == "started" else raw
                            if raw in ("installed", "failed") else "unknown")
            sha, at, error, log = entry.get("sha"), entry.get("at"), entry.get("error"), entry.get("log")
        if for_report:
            # A report can overlap activation. Keep the ordinary status API unchanged.
            revision = installed_revision(name)
            initial_revisions[name] = (revision, activated_timestamp(name, revision))
            if installation == "interrupted":
                installation = "unknown"
        probe_start_ns = perf_counter_ns()
        evidence = None
        try:
            if depth == "quick":
                evidence = quick_component_check(name)
                health = "unknown"
            else:
                result = probe(name)
                health = "healthy" if result is True else "unhealthy" if result is False else "unknown"
        except Exception:
            health = "unknown"
        finally:
            probe_durations[name] = round((perf_counter_ns() - probe_start_ns) / 1_000_000, 2)
        release = read_bastion_evidence() if name == "gway-bastion" else None
        if release:
            health = release["runtime"]
            evidence = release["evidence"]
        components.append({"name": name, "evidence": evidence, "attempted_sha": sha,
                           "attempted_at": at, "installation": installation,
                           "health": health, "installed_sha": release["activated_sha"] if release else installed_revision(name),
                           "release_state": release["release_state"] if release else None,
                           "staged_sha": release["staged_sha"] if release else None,
                           "error": error, "log": log})
    kiosk_verified = False
    if depth == "deep":
        for item in components:
            if item["name"] == "gway-ap-kiosk":
                kiosk_verified = kiosk_activation_evidence(item["installed_sha"])
    for item in components:
        item["activated_at"] = activated_timestamp(item["name"], item["installed_sha"])
        if for_report:
            name = item["name"]
            observed = (item["installed_sha"], item["activated_at"])
            if initial_revisions[name] != observed or installed_revision(name) != observed[0]:
                item.update(health="unknown", installed_sha=None, activated_at=None,
                            staged_sha=None, release_state=None, evidence=None)
    checked_at = datetime.now(timezone.utc).isoformat()
    for item in components:
        item["deployment_evidence"] = adapt_component(
            item, observed_at=checked_at, depth=depth,
            kiosk_activation_verified=kiosk_verified if item["name"] == "gway-ap-kiosk" else False)
    total_ms = round((perf_counter_ns() - started_ns) / 1_000_000, 2)
    _LOG.info("status timing total_ms=%.2f journal_ms=%.2f probe_ms=%s",
              total_ms, journal_ms, probe_durations)
    report = {"schema": "gway-remote/status/v1", "depth": depth, "node": platform.node(),
            "checked_at": checked_at,
            "components": components, "power": power_probe(), "watchdog": watchdog_inspect()}
    # Only genuine local deep observations refresh the shared volatile view.
    if not for_report and depth == "deep" and directory == DEFAULT_DIR and probe is component_health:
        publish_local_status(report)
    return report


def format_status(report):
    rows = ["Gway Remote — " + report["node"], "",
            f'{"Component":<19} {"Attempted SHA":<13} {"Installed SHA":<14} {"Installation":<17} Health']
    for item in report["components"]:
        sha = (item["attempted_sha"] or "—")[:12]
        installed = (item.get("installed_sha") or "unknown")[:12]
        rows.append(f'{item["name"]:<19} {sha:<13} {installed:<14} {item["installation"]:<17} {item["health"]}')
        if item.get("release_state"):
            rows.append(f'  Release: {item["release_state"]}; staged SHA: {(item.get("staged_sha") or "unknown")[:12]}')
        if item["error"]:
            rows.append("  Error: " + str(item["error"]))
    rows.append("")
    rows.append(format_power(report.get("power", {"status": "unavailable"})))
    rows.append(format_watchdog(report.get("watchdog", {"status": "unavailable", "devices": []})))
    rows.append("Installed revision is independently read from release links when available; unknown otherwise.")
    return "\n".join(rows)
