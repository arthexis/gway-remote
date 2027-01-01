"""Bounded public projection of existing deployment evidence. No polling I/O."""
from datetime import datetime, timezone
import os
import re
import subprocess

from .reconcile import TARGETS

_NAMES = {"lcd_sound": "gway-lcd-sound", "agentops": "gway-agent-ops",
          "ocpp_reports": "ocpp-reports", "ocpp_csms": "ocpp-csms",
          "rfid": "gway-rfid"}
_REPOS = dict(TARGETS, arthexis="arthexis/arthexis")
_PHASES = ("queued", "preflight", "waiting_for_reservation", "staging",
           "activating", "verifying", "terminal")
_REASONS = {
    "runner_timeout": "timeout", "runner_error": "installer",
    "worker_outcome_unconfirmed": "interrupted",
    "deployment_invalid_application": "dependency",
    "deployment_unknown_application": "dependency",
    "deployment_permission_denied": "permission",
    "deployment_declaration_drift": "revision_mismatch",
    "deployment_request_not_found": "receipt_absent",
    "deployment_node_protocol_unavailable": "connectivity",
    "deployment_ssh_unverified": "connectivity",
    "deployment_pinned_transport_unavailable": "connectivity",
    "deployment_execution_disabled": "permission",
    "deployment_inventory_binding_denied": "permission",
    "deployment_not_enabled": "permission",
    "deployment_no_declaration": "dependency",
    "deployment_declaration_invalid": "dependency",
    "deployment_declaration_unavailable": "dependency",
    "deployment_capacity": "capacity", "deployment_busy": "reservation",
    "deployment_timeout": "timeout",
}


def failure(exc):
    """Only fixed exceptions from known gates are safe to classify."""
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(exc, BlockingIOError) or str(exc) in (
            "operator deployment lock unavailable within 900s", "executor admission frozen"):
        return "reservation"
    if str(exc) == "deployment request revision or declaration changed":
        return "revision_mismatch"
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, FileNotFoundError):
        return "dependency"
    if isinstance(exc, ConnectionError):
        return "connectivity"
    if isinstance(exc, RuntimeError) and str(exc).startswith("deployment deferred:"):
        return "capacity"
    return "preflight"


def stamp():
    return datetime.now(timezone.utc).isoformat()


def _revision(value):
    if isinstance(value, str) and re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{12}(?:-dev)?)", value):
        return value


def installed(application):
    if application == "gway_remote_rust":
        from .quality_rust_status import observe
        return observe()[0]
    name = _NAMES.get(application, application)
    if name in dict(TARGETS):
        try:
            from .status import installed_revision
            return _revision(installed_revision(name))
        except Exception:
            # Observation must never cause a retry of an installer.
            return None


def observe(application, before=None):
    """Sample once under the owner lock. A moving active pointer invalidates health."""
    if application == "gway_remote_rust":
        from .quality_rust_status import observe as rust_observation
        revision, health = rust_observation()
        return {"installed_revision": revision, "health": health,
                "observed_at": stamp(),
                "mutated": True if before and revision and revision != before else None}
    name = _NAMES.get(application, application)
    revision = installed(name)
    health = None
    if revision:
        try:
            from .health import component_health
            health = component_health(name)
            if name == "gway-ap-kiosk":
                from .status import kiosk_activation_evidence
                if not kiosk_activation_evidence(revision):
                    health = None
        except Exception:
            health = None
        if installed(name) != revision:
            revision = health = None
    return {"installed_revision": revision, "health": health,
            "observed_at": stamp(),
            "mutated": True if before and revision and revision != before else None}


def _time(value):
    if type(value) is str and len(value) <= 40:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass


def _full_revision(value):
    value = _revision(value)
    return value if value and len(value) == 40 else None


def _launcher_uid(value):
    # A numeric effective identity of the local launcher, not an OAuth subject
    # or an assertion about privilege changes inside the product installer.
    return value if type(value) is int and 0 <= value < 2**32 - 1 else None


def _repository(value):
    # GitHub owner/name metadata only: never a URL, path or executable.
    if (type(value) is str and len(value) <= 140
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}", value)
            and value.split("/", 1)[1] not in (".", "..")):
        return value.lower()
    return None


def progress(application, revision, receipt, *, code=None, synchronous=False,
             selected_revision=None, selected_repository=None):
    """Project only correlated receipts. No repository selection grants execution."""
    legacy_repository = _repository(_REPOS.get(_NAMES.get(application, application)))
    repository = (_repository(selected_repository) if selected_repository is not None
                  else legacy_repository)
    repository_source = ("request" if selected_repository is not None and repository else
                         "legacy" if repository else "unknown")
    observed_repository = _repository(receipt.get("repository"))
    repository_conflict = (
        (selected_repository is not None and not repository)
        or ("repository" in receipt and
            (not observed_repository or observed_repository != repository))
    )
    repository_match = ("exact" if repository and observed_repository == repository else
                        "mismatch" if repository_conflict else "unknown")
    state = receipt.get("state")
    phase = receipt.get("phase")
    if phase not in _PHASES:
        phase = {"accepted": "queued", "reserved": "preflight",
                 "running": "activating"}.get(state)
    reason = _REASONS.get(code)
    raw = receipt.get("reason")
    if type(raw) is str:
        reason = _REASONS.get(raw, raw if raw in (
            "permission", "dependency", "capacity", "reservation", "connectivity",
            "timeout", "preflight", "revision_mismatch", "installer") else reason)
    times = {}
    for field in ("started_at", "worker_at", "activation_at", "verification_at",
                  "observed_at", "outcome_at", "finished_at"):
        value = _time(receipt.get(field))
        if value:
            times[field] = value
    start = times.get("started_at")
    end = times.get("finished_at")
    observed = times.get("observed_at")
    actual = _revision(receipt.get("installed_revision"))
    selected = _full_revision(selected_revision if selected_revision is not None else revision)
    # The caller supplies the immutable request selection, not the newest ref.
    # During migration the legacy field remains a compatibility binding. If
    # both exist they must agree; an explicit receipt binding must agree too.
    selection_conflict = (
        (revision is not None and _full_revision(revision) != selected)
        or ("revision" in receipt and _full_revision(receipt["revision"]) != selected)
    )
    precision = ("full" if actual and len(actual) == 40 else
                 "prefix" if actual and len(actual) == 12 else
                 "development" if actual else "unknown")
    match = ("unknown" if not selected or not actual else
             "exact" if selected == actual else
             "prefix_only" if precision == "prefix" and selected.startswith(actual)
             else "mismatch")
    health = receipt.get("health")
    if type(health) is not bool:
        health = None
    mutated = receipt.get("mutated")
    if type(mutated) is not bool or state == "uncertain":
        mutated = None
    result, action = "unknown", "check_status"
    # Includes the 900 s canary reservation, 1800 s runner and cleanup margin.
    if state == "running" and start and (datetime.now(timezone.utc) - start).total_seconds() > 2820:
        reason, action, mutated = "stale", "reconcile_request", None
    elif state in ("succeeded", "failed"):
        phase = "terminal"
        action = "inspect_receipt"
        if state == "failed":
            result, reason = "failed", reason or "installer"
            if mutated is False and reason in ("capacity", "reservation"):
                result, action = "deferred", "wait_for_" + reason
        elif (not start or not observed or not end or not start <= observed <= end
              or not synchronous and (
                  receipt.get("cleanup_verified") is not True
                  or type(receipt.get("exit_code")) is not int or receipt["exit_code"] != 0
                  or not times.get("activation_at") or not times.get("verification_at")
                  or not start <= times["activation_at"] <= times["verification_at"] <= observed)):
            reason = "verification_missing"
        elif repository_conflict:
            result, reason = "unknown", "repository_mismatch"
        elif selection_conflict or match == "mismatch":
            result, reason = "failed", "revision_mismatch"
        elif health is False:
            result, reason = "failed", "unhealthy"
        elif (match == "exact" and health is True
              and raw is None and not reason and not receipt.get("cleanup_pending")
              # When the old field is absent, a selected SHA alone is not a
              # receipt. Require the existing correlated request observation.
              and (revision is not None or receipt.get("revision") == selected)
              # A repository not identified by the historical application
              # binding needs independent matching identity in the receipt.
              and (repository == legacy_repository or repository_match == "exact")):
            result, action = "verified", "none"
        else:
            reason = "verification_missing"
    elif state in ("accepted", "running"):
        result = "waiting" if phase in ("queued", "waiting_for_reservation") else "active"
        if phase == "queued":
            reason = "queue"
        elif phase == "waiting_for_reservation":
            reason = "reservation"
    elif reason == "receipt_absent":
        result, action = "absent", "reconcile_request"
    elif state == "staged":
        result, action = "staged", "review_activation"
    elif state == "rejected":
        result, action = "rejected", "review_admission"
        if reason in ("capacity", "reservation"):
            result, action = "deferred", "wait_for_" + reason
    else:
        reason = reason or ("interrupted" if receipt.get("recorded_state") else "unconfirmed")
    if synchronous and result == "unknown":
        action = "inspect_receipt"
    elapsed = None
    if start and (end or state in ("accepted", "running")):
        delta = ((end or datetime.now(timezone.utc)) - start).total_seconds()
        if delta >= 0:
            elapsed = int(delta * 1000)
    return {"repository": repository, "repository_source": repository_source,
            "observed_repository": observed_repository, "repository_match": repository_match,
            "authorized_revision": revision, "selected_revision": selected,
            "installed_revision": actual, "installed_revision_precision": precision,
            "revision_match": match, "launcher_uid": _launcher_uid(receipt.get("launcher_uid")),
            "health": health, "phase": phase, "outcome": result,
            "reason": reason, "next_action": action, "mutated": mutated,
            "retry_eligible": result == "deferred" and mutated is False,
            "timestamps": {k: v.isoformat() for k, v in times.items()},
            "elapsed_ms": elapsed}


def transport_code(exc):
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "deployment_timeout"
    if isinstance(exc, (OSError, subprocess.SubprocessError)) and not isinstance(exc, PermissionError):
        return "deployment_node_protocol_unavailable"


def public_receipt(receipt):
    """Retain legacy fields without forwarding runner output or arbitrary reasons."""
    result = {k: receipt[k] for k in ("application", "request_id", "revision", "state")
              if k in receipt}
    for key in ("started_at", "finished_at", "outcome_at"):
        if _time(receipt.get(key)):
            result[key] = receipt[key]
    for key in ("cleanup_verified", "cleanup_pending"):
        if type(receipt.get(key)) is bool:
            result[key] = receipt[key]
    if "exit_code" in receipt and type(receipt["exit_code"]) in (int, type(None)):
        result["exit_code"] = receipt["exit_code"]
    uid = _launcher_uid(receipt.get("launcher_uid"))
    if uid is not None:
        result["launcher_uid"] = uid
    if receipt.get("recorded_state") in ("accepted", "running"):
        result["recorded_state"] = receipt["recorded_state"]
    if re.fullmatch("[0-9a-f]{64}", str(receipt.get("declaration_sha256"))):
        result["declaration_sha256"] = receipt["declaration_sha256"]
    if receipt.get("reason") in ("runner_timeout", "runner_error", "worker_outcome_unconfirmed"):
        result["reason"] = receipt["reason"]
    return result


def batch_progress(name, sha, started, status, observed=None, *, reason=None, launcher_uid=None,
                   selected_repository=None):
    """The synchronous appliance workflow uses its own run identity and owner lock."""
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    record = {"started_at": started, "finished_at": stamp(), **(observed or {})}
    record["launcher_uid"] = launcher_uid if status != "blocked" else None
    if status == "blocked":
        record.update(state="rejected", phase="preflight", reason=reason or "preflight", mutated=False)
    elif status == "failed":
        record.update(state="failed", reason=reason or "installer")
    elif status == "installed":
        record.update(state="succeeded")
    elif status == "staged":
        record.update(state="staged", phase="staging")
    else:
        record.update(state="uncertain", phase="terminal")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    return {"node": "gway-001", "workflow_attempt": attempt if re.fullmatch(
        r"[1-9][0-9]{0,9}", attempt) else None, "workflow_run_id": run_id if re.fullmatch(
        r"[1-9][0-9]{0,19}", run_id) else None,
        **progress(name, sha if status != "blocked" else None, record, synchronous=True,
                   selected_revision=sha, selected_repository=selected_repository)}
