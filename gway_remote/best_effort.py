"""Plan without exclusivity and serialize only publication transactions."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path

from .canary_deploy import health as canary_health
from .deployment_progress import batch_progress, failure, stamp
from .deployment_sound import DeploymentSound, installation_finished
from .attempt_policy import plan
from .appliance_publication import begin as begin_publication
from .attempts import DEFAULT_DIR, read_attempt, read_attempts, mark
from .github_state import collect, main_head, ci_for_head
from .installer_output import capture_installation
from .logs import log_filename, read_log, sanitize
from .reconcile import TARGETS

INSTALLERS = {
    "ocpp-csms": "deploy_csms",
    "ocpp-reports": "deploy_reports",
    "gway-lcd-sound": "deploy_lcd_sound",
    "gway-agent-ops": "deploy_agent_ops",
    "gway-ap-kiosk": "deploy_ap_kiosk",
    "gway-rfid": "deploy_rfid",
    "gway-bastion": "deploy_bastion",
    "aeon-mud": "deploy_aeon_mud",
}


@contextmanager
def component_publication(directory, name):
    """Serialize writes only to this component's invocation and output files."""
    import threading
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("installer descriptor capture requires a dedicated process")
    from .canary_deploy import _validate, publication_checks
    from .attempts import receipt_path
    path = receipt_path(directory, name).with_suffix(".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        _validate(path, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("component deployment already active") from exc
        _validate(path, fd)
        publication_checks()
        yield handle
        _validate(path, fd)


def _check_publication(directory, name, sha, prior):
    current = read_attempt(directory, name)
    if current != prior and not (current and current["sha"].lower() == sha.lower()
                                 and current.get("status") == "installed"):
        raise RuntimeError("component publication changed during preflight")


def execute(client, now, installers, directory=DEFAULT_DIR, *, bypass_quiet=False, retry_failed=False, verify=None, deploy_all=False, target=None):
    """Call only under a trusted runner. Installer errors are recorded and isolated.

    Re-check all main heads before each component. A changing head aborts the
    remaining batch rather than deploying a stale revision.
    """
    if target is not None and target not in dict(TARGETS):
        raise ValueError("unknown deployment target")
    if target is not None and not deploy_all:
        raise ValueError("target selection requires explicit --all")
    from .deployment_policy import require_local_deployment
    approved = set(require_local_deployment(target))
    directory = Path(directory)
    if deploy_all:
        # Explicit --all bypasses the quiet period, never main-branch CI.
        snapshot = tuple((name, repo, main_head(client, repo)) for name, repo in TARGETS
                         if name == target or (target is None and name in approved))
        results = []
        for name, repo, sha in snapshot:
            started = stamp()
            invoked = False
            launcher_uid = None
            try:
                prior = read_attempt(directory, name)
                ci = ci_for_head(client, repo, sha)
                if ci != "success":
                    results.append({"name": name, "sha": sha, "status": "blocked",
                                    "progress": batch_progress(name, sha, started, "blocked", reason="dependency", selected_repository=repo),
                                    "reason": f"merged PR CI {ci}; successful merged PR CI required"})
                    continue
                if main_head(client, repo).lower() != sha.lower():
                    results.append({"name": name, "sha": sha, "status": "blocked",
                                    "progress": batch_progress(name, sha, started, "blocked", reason="revision_mismatch", selected_repository=repo),
                                    "reason": "main SHA changed during deployment"})
                    continue
                with component_publication(directory, name) as handle:
                    _check_publication(directory, name, sha, prior)
                    canary_health()
                    filename = log_filename(name, sha)
                    mark(name, sha, "started", directory, log=filename)
                    returned = begin_publication(directory, name, sha, handle)
                    notify = DeploymentSound(name, revision=sha)
                    notify("deploy-started")
                    try:
                        with capture_installation(directory, name, sha, filename):
                            invoked = True
                            launcher_uid = os.geteuid()
                            installers[name](sha)
                            if verify is not None:
                                verify(name, sha)
                    except Exception as exc:
                        notify("deploy-failed")
                        mark(name, sha, "failed", directory, error=exc, log=filename)
                        tail = read_log(directory, name=name, lines=40)
                        if tail:
                            print(f"Installer failure tail for {name} ({filename}):\n{tail}", flush=True)
                        results.append({"name": name, "sha": sha, "status": "failed",
                                        "progress": batch_progress(name, sha, started, "failed", launcher_uid=launcher_uid, selected_repository=repo),
                                        "log": filename, "reason": sanitize(str(exc))[:500]})
                        continue
                    observed = installation_finished(notify, name, sha)
                    outcome = "staged" if name == "gway-bastion" else "installed"
                    mark(name, sha, outcome, directory, log=filename)
                    returned()
                    results.append({"name": name, "sha": sha, "status": outcome, "log": filename,
                                    "progress": batch_progress(name, sha, started, outcome, observed, launcher_uid=launcher_uid, selected_repository=repo)})
            except Exception as exc:
                if invoked:
                    # A receipt or diagnostic failure after invocation cannot
                    # establish that the installer made no changes.
                    results.append({"name": name, "sha": sha, "status": "failed",
                                    "progress": batch_progress(name, sha, started, "unknown", launcher_uid=launcher_uid, selected_repository=repo),
                                    "log": filename, "reason": "installation outcome unconfirmed"})
                    continue
                results.append({"name": name, "sha": sha, "status": "blocked",
                                "progress": batch_progress(name, sha, started, "blocked", reason=failure(exc), selected_repository=repo),
                                "reason": f"preflight unavailable: {sanitize(str(exc))[:400]}"})
        unsuccessful = [row for row in results if row["status"] not in ("installed", "staged")]
        return {"decision": "partial" if unsuccessful else "completed",
                "reason": (f"{len(unsuccessful)} of {len(results)} repositories not deployed"
                           if unsuccessful else "all selected repositories deployed"),
                "results": results}
    prior = read_attempts(directory)
    attempted = {name: row["sha"] for name, row in prior.items()}
    if retry_failed:
        if not bypass_quiet:
            raise ValueError('failed retry requires explicit manual --now')
        for name, entry in prior.items():
            if entry.get('status') == 'failed':
                attempted.pop(name, None)
    # Restrict planning and CI requirements to managed applications only.
    snapshot = tuple(candidate for candidate in collect(client, attempted)
                     if candidate.name in approved)
    decision = plan(snapshot, now, bypass_quiet=bypass_quiet, managed=approved)
    if decision.state != "ready":
        return {"decision": decision.state, "reason": decision.reason, "results": []}
    results = []
    for name, sha in decision.pending:
        repo = dict(TARGETS)[name]
        started = stamp()
        if any(main_head(client, dict(TARGETS)[state.name]).lower() != state.sha.lower()
               for state in snapshot):
            return {"decision": "stale", "reason": "main revision changed",
                    "results": results}
        with component_publication(directory, name) as handle:
            # Another publisher may have completed during discovery or CI.
            if read_attempt(directory, name) != prior.get(name):
                return {"decision": "stale", "reason": "attempt changed", "results": results}
            canary_health()
            filename = log_filename(name, sha)
            # Persist before running; an interrupted attempt is never auto-retried.
            mark(name, sha, "started", directory, log=filename)
            returned = begin_publication(directory, name, sha, handle)
            notify = DeploymentSound(name, revision=sha)
            notify("deploy-started")
            launcher_uid = None
            try:
                with capture_installation(directory, name, sha, filename):
                    launcher_uid = os.geteuid()
                    installers[name](sha)
                    if verify is not None:
                        verify(name, sha)
            except Exception as exc:
                notify("deploy-failed")
                mark(name, sha, "failed", directory, error=exc, log=filename)
                results.append({"name": name, "sha": sha, "status": "failed",
                                "progress": batch_progress(name, sha, started, "failed", launcher_uid=launcher_uid, selected_repository=repo),
                                "log": filename, "error": sanitize(str(exc))[:500]})
                break
            else:
                observed = installation_finished(notify, name, sha)
                mark(name, sha, "installed", directory, log=filename)
                returned()
                results.append({"name": name, "sha": sha, "status": "installed",
                                "progress": batch_progress(name, sha, started, "installed", observed, launcher_uid=launcher_uid, selected_repository=repo),
                                "log": filename})
    return {"decision": "completed", "results": results}

def manual_execute(client, name, sha, installer, directory=DEFAULT_DIR):
    """A new explicit request may reinstall the same approved revision."""
    from .github_state import ci_for_head
    from .reconcile import _SHA
    if name not in INSTALLERS or not _SHA.fullmatch(sha):
        raise ValueError("invalid manual deployment target")
    from .deployment_policy import require_local_deployment
    require_local_deployment(name)
    directory = Path(directory)
    prior = read_attempt(directory, name)
    repo = dict(TARGETS)[name]
    if main_head(client, repo).lower() != sha.lower():
        raise ValueError("manual SHA must match current main head")
    if ci_for_head(client, repo, sha) != "success":
        raise ValueError("manual SHA requires successful main CI")
    if main_head(client, repo).lower() != sha.lower():
        raise ValueError("manual SHA changed during CI check")
    with component_publication(directory, name) as handle:
        _check_publication(directory, name, sha, prior)
        return _run_locked_attempt(name, sha, installer, directory, handle)


def _run_locked_attempt(name, sha, installer, directory, handle=None):
    """Persist one exact installation attempt under its component transaction."""
    canary_health()
    filename = log_filename(name, sha)
    mark(name, sha, "started", directory, log=filename)
    returned = begin_publication(directory, name, sha, handle)
    notify = DeploymentSound(name, revision=sha)
    notify("deploy-started")
    try:
        with capture_installation(directory, name, sha, filename):
            installer(sha)
    except Exception as exc:
        notify("deploy-failed")
        mark(name, sha, "failed", directory, error=exc, log=filename)
        raise
    installation_finished(notify, name, sha)
    outcome = "staged" if name == "gway-bastion" else "installed"
    mark(name, sha, outcome, directory, log=filename)
    returned()
    return {"decision": "completed", "name": name, "sha": sha, "status": outcome}
