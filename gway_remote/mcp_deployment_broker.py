"""Node-local deployment broker for root-provisioned MCP providers.

The authenticated node protocol may invoke run as its existing effective user;
Watchtower must never supply
runner paths, arbitrary arguments, or environment variables.
"""
import argparse
import ast
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import sys
import re
import stat
import subprocess
import tempfile
import time
from datetime import datetime, timezone, timedelta

from . import canary_deploy, deployment_progress as evidence
from . import PACKAGE_DIRECTORY, LIVE_PACKAGE_COMPATIBILITY
from .mcp_deployment_resolver import resolve_deployment
from .node_exec_worker import (_capture_cgroup, _cleanup_evidence, unit_name,
                               user_manager_env, Jobs)
from .node_exec_contract import (SYSTEMD_RUNTIME_MARGIN_SECONDS,
                                 SYSTEMD_STOP_GRACE_SECONDS, LAUNCH_ACK_SECONDS)

STATE_DIR = Path("/var/lib/gway-mcp-deploy")
LOCK_NAME = ".managed-provider.lock"
PENDING = "pending-cleanup.json"
DEPLOYMENT_SECONDS = 1800
PACKAGE_AT_IMPORT = PACKAGE_DIRECTORY


def _trusted(path, *, executable=False, directory=False):
    target = Path(path)
    if target.is_symlink() or any(parent.is_symlink() for parent in target.parents):
        raise PermissionError("symlink deployment path denied")
    info = target.stat()
    if info.st_mode & 0o022 or info.st_uid not in (0, os.geteuid()):
        raise PermissionError("untrusted deployment path owner or mode")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError("deployment checkout is not a directory")
    elif not stat.S_ISREG(info.st_mode) or (executable and not info.st_mode & 0o111):
        raise PermissionError("unsafe deployment runner")
    return target


def _receipt_path(application, state_dir):
    return state_dir / ("status-" + application + ".json")


def _write_receipt(path, payload):
    _trusted(path.parent, directory=True)
    if path.is_symlink():
        raise PermissionError("symlink receipt denied")
    if path.exists():
        _trusted(path)
    fd, tmp = tempfile.mkstemp(prefix=".deploy-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(payload, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _eligible(application, *, resolve=resolve_deployment):
    deployment = resolve(application)
    checkout = _trusted(deployment["checkout"], directory=True)
    runner = _trusted(deployment["runner"], executable=True)
    if not runner.is_relative_to(checkout):
        raise PermissionError("runner outside checkout")
    # The repository owns checkout updates, staging, Ansible and activated-SHA
    # verification. The broker must not confuse the installed MCP revision
    # with the target deployment revision.
    for parent in (checkout, *tuple(p for p in runner.parents
                                   if p == checkout or checkout in p.parents)):
        _trusted(parent, directory=True)
    return deployment


def preview(application, *, resolve=resolve_deployment):
    declaration = resolve(application)
    return {"application": application, "revision": declaration["revision"],
            "status": "declared", "execution": "current-node-identity",
            "note": "read-only declaration; execution revalidates node-local state"}


def status(application, *, state_dir=STATE_DIR, resolve=resolve_deployment):
    resolve(application)
    path = _receipt_path(application, state_dir)
    if path.is_symlink():
        raise PermissionError("symlink receipt denied")
    _trusted(path.parent, directory=True)
    if path.parent.stat().st_uid != os.geteuid() or path.parent.stat().st_mode & 0o077:
        raise PermissionError("deployment receipt directory must be private to operator")
    if not path.exists():
        return {"application": application, "state": "never_run"}
    _trusted(path)
    with path.open("r", encoding="utf-8") as stream:
        receipt = json.load(stream)
    if (type(receipt) is not dict or receipt.get("application") != application
            or receipt.get("state") not in {"running", "succeeded", "failed", "uncertain"}):
        raise ValueError("invalid deployment receipt")
    return receipt


def _cleanup_id(request_id):
    return hashlib.sha256(("provider-deployment:" + request_id).encode()).hexdigest()[:32]


def _pending_path(state_dir, application=None):
    if application is None:
        return state_dir / PENDING
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", application):
        raise ValueError("invalid deployment application")
    return state_dir / ("pending-cleanup-" + application + ".json")


def cleanup_outstanding(state_dir):
    return os.path.lexists(state_dir / PENDING) or any(state_dir.glob("pending-cleanup-*.json"))


def _checkout_chain(checkout):
    # Bind mounts may expose one checkout through different absolute paths.
    path = Path(checkout)
    chain = []
    for part in (path, *path.parents):
        info = part.stat()
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError("invalid deployment checkout")
        chain.append([info.st_dev, info.st_ino])
    return chain


def _read_pending(state_dir, application=None):
    try:
        return _load_pending(state_dir, application)
    except FileNotFoundError:
        # Another observer may finish the verified receipt while we poll.
        if os.path.lexists(_pending_path(state_dir, application)):
            raise
        return None


def _load_pending(state_dir, application=None):
    path = _pending_path(state_dir, application)
    if not path.exists() and not path.is_symlink():
        return None
    _trusted(path)
    info = path.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 65536:
        raise PermissionError("untrusted deployment cleanup receipt")
    result = json.loads(path.read_text())
    if (type(result) is not dict or not isinstance(result.get("request_id"), str)
            or not _REQUEST_ID.fullmatch(result["request_id"])
            or not isinstance(result.get("application"), str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", result["application"])
            or type(result.get("binding")) is not dict):
        raise ValueError("invalid deployment cleanup receipt")
    if application is not None and result["application"] != application:
        raise ValueError("cleanup application mismatch")
    return result


def _finalize_pending(state_dir, application=None):
    """Caller holds the provider lock. Never publish before kernel evidence."""
    pending = _read_pending(state_dir, application)
    if pending is None:
        return True
    rid = pending["request_id"]
    binding = pending["binding"]
    if (set(binding) != {"cgroup", "boot", "namespace"}
            or not all(isinstance(value, str) and value for value in binding.values())
            or not _cleanup_evidence(_cleanup_id(rid), binding)):
        return False
    path = _request_path(rid, state_dir)
    _trusted(path)
    receipt = json.loads(path.read_text())
    if any(receipt.get(k) != pending[k] for k in
           ("request_id", "application", "revision", "declaration_sha256")):
        raise PermissionError("deployment cleanup binding mismatch")
    outcome = pending.get("outcome") or {"state": "uncertain", "exit_code": None,
                                         "reason": "worker_outcome_unconfirmed"}
    state, code = outcome.get("state"), outcome.get("exit_code")
    if (state not in {"succeeded", "failed", "uncertain"}
            or (code is not None and type(code) is not int)
            or (state == "succeeded" and code != 0)
            or (state == "failed" and code == 0)
            or (state == "uncertain" and code is not None)):
        raise ValueError("invalid staged deployment outcome")
    terminal = {**receipt, "mutated": None, **outcome, "cleanup_verified": True,
                "phase": "terminal", "activation_at": pending.get("activation_at"),
                "finished_at": datetime.now(timezone.utc).isoformat()}
    if "outcome_at" in pending:
        terminal["outcome_at"] = pending["outcome_at"]
    if evidence._launcher_uid(pending.get("launcher_uid")) is not None:
        terminal["launcher_uid"] = pending["launcher_uid"]
    if receipt.get("cleanup_verified"):
        if any(receipt.get(k) != v for k, v in outcome.items()):
            raise ValueError("conflicting terminal deployment receipt")
        terminal = receipt
    elif receipt.get("state") != "running":
        raise ValueError("unexpected deployment receipt state")
    else:
        _write_receipt(path, terminal)
    _write_receipt(_receipt_path(pending["application"], state_dir), terminal)
    _pending_path(state_dir, application).unlink()
    directory_fd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    return True





def _provider_lock(state_dir, name=LOCK_NAME, *, shared=False):
    _private_state(state_dir)
    lock_path = state_dir / name
    if lock_path.is_symlink():
        raise PermissionError("symlink lock denied")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("untrusted lock")
        if info.st_nlink != 1 or not os.path.samestat(info, lock_path.lstat()):
            raise PermissionError("deployment lock identity changed")
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _publication(state_dir, application):
    _pending_path(state_dir, application)
    with ExitStack() as stack:
        # Old writers, upgrade drain and administrative transitions take
        # exclusive access. Ordinary publishers can all proceed together.
        stack.callback(os.close, _provider_lock(state_dir, shared=True))
        stack.callback(os.close, _provider_lock(state_dir, ".publication-" + application))
        yield


def _reconcile_pending(state_dir, application, request_id):
    legacy = os.path.lexists(state_dir / PENDING)
    if not legacy and not os.path.lexists(_pending_path(state_dir, application)):
        return
    with ExitStack() as stack:
        try:
            if legacy:
                stack.callback(os.close, _provider_lock(state_dir))
            else:
                stack.enter_context(_publication(state_dir, application))
        except BlockingIOError:
            return
        key = None if legacy else application
        pending = _read_pending(state_dir, key)
        if pending and (pending["request_id"], pending["application"]) == (request_id, application):
            _finalize_pending(state_dir, key)


@contextmanager
def _admission(jobs=None):
    """Serialize provider admission with the existing executor freeze."""
    jobs = Jobs() if jobs is None else jobs
    with jobs.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM job_admission_gate").fetchone():
            raise PermissionError("executor admission frozen")
        yield


def _require_current_package():
    # An older immutable worker may continue across a compatible pointer
    # switch, but never enter an incompatible ledger epoch after thaw.
    active = Path("/opt/gway-remote/gway_remote").resolve(strict=True)
    if PACKAGE_AT_IMPORT == active:
        return
    tree = ast.parse((active / "__init__.py").read_text())
    epochs = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and any(
                  isinstance(t, ast.Name) and t.id == "LIVE_PACKAGE_COMPATIBILITY"
                  for t in node.targets)]
    if (len(epochs) != 1 or type(epochs[0]) is not int
            or epochs[0] != LIVE_PACKAGE_COMPATIBILITY):
        raise PermissionError("deployment worker package superseded")


def deployments_drained(state_dir=STATE_DIR):
    """Use existing provider/worker locks and independent cleanup evidence."""
    if not os.path.lexists(state_dir):
        return True
    _private_state(state_dir)
    try:
        fd = _provider_lock(state_dir)
    except BlockingIOError:
        return False
    try:
        if not _finalize_pending(state_dir):
            return False
        for path in state_dir.glob("pending-cleanup-*.json"):
            if not _finalize_pending(state_dir, path.stem.removeprefix("pending-cleanup-")):
                return False
        for path in state_dir.glob("status-*.json"):
            _trusted(path)
            if json.loads(path.read_text()).get("state") not in {
                    "succeeded", "failed", "uncertain"}:
                return False
        for path in state_dir.glob(".request-lock-*"):
            _trusted(path)
            lock = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                info = os.fstat(lock)
                if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise PermissionError("unsafe worker lock")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
            finally:
                os.close(lock)
        return True
    finally:
        os.close(fd)


def run(application, *, request_id=None, state_dir=STATE_DIR, resolve=resolve_deployment,
        invoke=subprocess.run, expected_revision=None, expected_declaration_sha256=None,
        jobs=None):
    """Run only inside the typed request's managed unit; stage, never attest cleanup."""
    if request_id is None:
        raise PermissionError("typed deployment request required")
    declaration = _eligible(application, resolve=resolve)
    with _publication(state_dir, application):
        if os.path.lexists(state_dir / PENDING):
            raise BlockingIOError("legacy deployment cleanup pending")
        if not _finalize_pending(state_dir, application):
            raise BlockingIOError("deployment cleanup pending")
        for path in state_dir.glob("status-*.json"):
            _trusted(path)
            previous = json.loads(path.read_text())
            if previous.get("state") == "running":
                other = path.stem.removeprefix("status-")
                if (other == application or
                        (not os.path.lexists(_pending_path(state_dir, other))
                         and json.loads(path.read_text()).get("state") == "running")):
                    raise BlockingIOError("legacy deployment cleanup unverified")
        if (_eligible(application, resolve=resolve) != declaration
                or declaration["revision"] != expected_revision
                or _declaration_digest(declaration) != expected_declaration_sha256):
            raise PermissionError("deployment request revision or declaration changed")
        path = _request_path(request_id, state_dir)
        _trusted(path)
        receipt = json.loads(path.read_text())
        if any(receipt.get(k) != v for k, v in {
            "application": application, "request_id": request_id,
            "revision": expected_revision, "declaration_sha256": expected_declaration_sha256,
            "state": "running"}.items()):
            raise PermissionError("deployment worker receipt mismatch")
        with _admission(jobs):
            _require_current_package()
            binding = dict(zip(("cgroup", "boot", "namespace"),
                               _capture_cgroup(_cleanup_id(request_id)), strict=True))
            # The existing short SQLite admission transaction serializes the
            # check and publication of checkout bindings, never the installer.
            checkout = str(Path(declaration["checkout"]).resolve(strict=True))
            chain = _checkout_chain(checkout)
            for path in state_dir.glob("pending-cleanup-*.json"):
                other = path.stem.removeprefix("pending-cleanup-")
                previous = _read_pending(state_dir, other)
                if previous is not None:
                    if (type(previous.get("checkout")) is not str
                            or not Path(previous["checkout"]).is_absolute()):
                        raise ValueError("missing cleanup checkout binding")
                    prior = Path(previous["checkout"])
                    previous_chain = previous.get("checkout_chain")
                    if (type(previous_chain) is not list or not previous_chain
                            or any(type(pair) is not list or len(pair) != 2
                                   or any(type(n) is not int for n in pair) for pair in previous_chain)):
                        raise ValueError("missing checkout identity")
                    if (prior.is_relative_to(checkout) or Path(checkout).is_relative_to(prior)
                            or chain[0] in previous_chain or previous_chain[0] in chain):
                        raise BlockingIOError("deployment checkout still in use")
            pending = {**receipt, "checkout": checkout, "checkout_chain": chain, "binding": binding, "phase": "staging", "mutated": None}
            _write_receipt(_pending_path(state_dir, application), pending)
            _write_receipt(_receipt_path(application, state_dir), receipt)
        if _checkout_chain(checkout) != chain:
            raise PermissionError("deployment checkout changed before invocation")
        before = evidence.installed(application)
        pending.update(activation_at=evidence.stamp(), phase="activating", launcher_uid=os.geteuid())
        _write_receipt(_pending_path(state_dir, application), pending)
        started = time.monotonic()
        try:
            result = invoke([declaration["runner"]], cwd=declaration["checkout"],
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": pwd.getpwuid(os.geteuid()).pw_dir},
                            timeout=DEPLOYMENT_SECONDS, check=False)
            outcome = {"state": "succeeded" if result.returncode == 0 else "failed",
                       "exit_code": result.returncode}
        except subprocess.TimeoutExpired:
            outcome = {"state": "failed", "exit_code": None, "reason": "runner_timeout"}
        except FileNotFoundError:
            outcome = {"state": "failed", "exit_code": None, "reason": "dependency", "mutated": False}
        except PermissionError:
            outcome = {"state": "failed", "exit_code": None, "reason": "permission", "mutated": False}
        except OSError:
            outcome = {"state": "failed", "exit_code": None, "reason": "runner_error"}
        else:
            pending.update(phase="verifying", verification_at=evidence.stamp(), outcome=outcome)
            _write_receipt(_pending_path(state_dir, application), pending)
            # Respect the original unit deadline even after a slow installer.
            if time.monotonic() - started < DEPLOYMENT_SECONDS - 45:
                outcome.update(verification_at=pending["verification_at"],
                               **evidence.observe(application, before))
        _write_receipt(_pending_path(state_dir, application), {**pending, "outcome": outcome,
                                            "outcome_at": datetime.now(timezone.utc).isoformat()})
        return {**receipt, "cleanup_pending": True}


_REQUEST_ID = re.compile(r"[0-9a-f]{32}")


def _declaration_digest(declaration):
    return hashlib.sha256(json.dumps(declaration, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _request_path(request_id, state_dir):
    if type(request_id) is not str or not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("invalid deployment request ID")
    return state_dir / ("request-" + request_id + ".json")


def _private_state(state_dir):
    _trusted(state_dir, directory=True)
    info = state_dir.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("deployment state directory must be private")


def request_status(application, request_id, *, state_dir=STATE_DIR,
                   resolve=resolve_deployment, worker_claim=False):
    resolve(application)
    _private_state(state_dir)
    path = _request_path(request_id, state_dir)
    if not worker_claim:
        _reconcile_pending(state_dir, application, request_id)
    pending = _read_pending(state_dir, application) or _read_pending(state_dir)
    if path.is_symlink():
        raise PermissionError("symlink request receipt denied")
    if not path.exists():
        raise ValueError("deployment request not found")
    _trusted(path)
    if path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise PermissionError("untrusted request receipt")
    with path.open(encoding="utf-8") as stream:
        result = json.load(stream)
    if (type(result) is not dict or result.get("application") != application
            or result.get("request_id") != request_id
            or result.get("state") not in
            {"accepted", "running", "succeeded", "failed", "uncertain"}):
        raise PermissionError("deployment request binding mismatch")
    if "revocation" in result:
        # Never return the embedded private audit over the node protocol.
        if result["state"] != "uncertain":
            raise PermissionError("invalid revoked deployment claim")
        return {key: result[key] for key in ("request_id", "application", "revision",
                "declaration_sha256", "state", "mutated", "recorded_state", "started_at")}
    if "archive_sha256" in result:
        from .broker_history import lookup
        return lookup(state_dir, result)
    if pending and pending["request_id"] == request_id and result["state"] == "running":
        return {**result, "cleanup_pending": True,
                "phase": "verifying" if "outcome" in pending else pending.get("phase"),
                "activation_at": pending.get("activation_at"),
                "verification_at": pending.get("verification_at"), "mutated": None,
                **({"launcher_uid": pending["launcher_uid"]}
                   if evidence._launcher_uid(pending.get("launcher_uid")) is not None else {}),
                **({"reason": pending["outcome"]["reason"]}
                   if pending.get("outcome", {}).get("reason") else {})}
    # A running receipt is historical state. The worker holds its dedicated
    # flock until it writes a terminal receipt; without that lock we have no
    # proof it is still alive (including after a host restart).
    # A newly accepted request may legitimately be waiting for the spawned worker.
    # After the bounded startup grace period, absence of the lock is uncertain.
    accepted_stale = False
    if result["state"] == "accepted" and not worker_claim:
        try:
            started = datetime.fromisoformat(result["started_at"])
            accepted_stale = (started.tzinfo is not None and
                              datetime.now(timezone.utc) - started > timedelta(seconds=30))
        except (KeyError, TypeError, ValueError):
            accepted_stale = True
    if result["state"] == "running" or accepted_stale:
        lock_path = state_dir / (".request-lock-" + path.stem)
        if lock_path.is_symlink():
            raise PermissionError("symlink worker lock denied")
        active = False
        if lock_path.exists():
            _trusted(lock_path)
            info = lock_path.stat()
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("untrusted worker lock")
            fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        if not active:
            result = {**result, "state": "uncertain", "recorded_state": result["state"],
                      "mutated": None}
    return result



def _worker_argv(application, request_id):
    # The protocol may be imported via a root-owned package-release symlink.
    # Pin the already loaded release, not current, cwd, or inherited PYTHONPATH.
    package_root = PACKAGE_AT_IMPORT.parent
    bootstrap = ("import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                 "runpy.run_module('gway_remote.mcp_deployment_broker',run_name='__main__')")
    return [sys.executable, "-I", "-B", "-c", bootstrap, str(package_root),
            "worker", application, request_id]

def _launch_worker(argv, **kwargs):
    """Use the existing unprivileged systemd manager, not a detached shell."""
    rid = argv[-1]
    command = ["systemd-run", "--user", "--collect",
               "--unit=" + unit_name(_cleanup_id(rid)),
               "--property=RuntimeMaxSec=" + str(DEPLOYMENT_SECONDS + SYSTEMD_RUNTIME_MARGIN_SECONDS
                                               + (canary_deploy.WAIT_SECONDS + 10 if canary_deploy.local() else 0)),
               "--property=KillMode=control-group",
               "--property=TimeoutStopSec=" + str(SYSTEMD_STOP_GRACE_SECONDS) + "s",
               "--property=Restart=no",
               "--property=StandardOutput=null", "--property=StandardError=null",
               *argv]
    subprocess.run(command, env=user_manager_env(), capture_output=True,
                   timeout=LAUNCH_ACK_SECONDS, check=True)


def _uncertain_launch(path, receipt):
    """Do not overwrite a worker's claim if the launch acknowledgement was lost."""
    lock_path = path.parent / (".request-lock-" + path.stem)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("untrusted worker lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**receipt, "state": "uncertain"}
        current = json.loads(path.read_text())
        if current["state"] == "accepted":
            current = {**current, "state": "uncertain"}
            _write_receipt(path, current)
        return current
    finally:
        os.close(fd)


def accept(application, request_id, *, expected_revision, state_dir=STATE_DIR,
           resolve=resolve_deployment, spawn=None, jobs=None):
    """Durably claim a request before launching a managed, unprivileged worker.

    No retry of an existing ID ever starts another process. An interrupted
    accepted/running request remains uncertain, not implicitly successful.
    """
    if type(expected_revision) is not str or not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
        raise ValueError("invalid expected deployment revision")
    declaration = _eligible(application, resolve=resolve)
    if declaration["revision"] != expected_revision:
        raise PermissionError("deployment revision changed since preview")
    _private_state(state_dir)
    path = _request_path(request_id, state_dir)
    if path.is_symlink():
        raise PermissionError("symlink request receipt denied")
    if path.exists():
        try:
            existing = request_status(application, request_id, state_dir=state_dir, resolve=resolve)
        except ValueError:
            return {"application": application, "request_id": request_id, "state": "uncertain"}
        if (existing.get("state") == "uncertain" and "revision" not in existing):
            return existing
        if (existing.get("revision") != declaration["revision"]
                or existing.get("declaration_sha256") != _declaration_digest(declaration)):
            raise PermissionError("request bound to another deployment revision")
        return existing
    with _admission(jobs):
        _require_current_package()
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            try:
                existing = request_status(application, request_id, state_dir=state_dir,
                                          resolve=resolve, worker_claim=True)
            except ValueError:
                # Another process may still be fsyncing its initial receipt.
                # Never interpret an incomplete durable claim as permission to retry.
                return {"application": application, "request_id": request_id,
                        "state": "uncertain"}
            if (existing.get("state") == "uncertain" and "revision" not in existing):
                return existing
            if (existing["revision"] != declaration["revision"] or
                    existing.get("declaration_sha256") != _declaration_digest(declaration)):
                raise PermissionError("request bound to another deployment revision")
            return existing
        receipt = {"application": application, "request_id": request_id,
                   "revision": declaration["revision"],
                   "declaration_sha256": _declaration_digest(declaration),
                   "state": "accepted", "phase": "queued", "mutated": False,
                   "started_at": datetime.now(timezone.utc).isoformat()}
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(receipt, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            dirfd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        except BaseException:
            # Fail closed: the claimed ID is never automatically dispatched again.
            raise
        try:
            (spawn or _launch_worker)(_worker_argv(application, request_id),
                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True,
                  start_new_session=True,
                  env={"PATH": "/usr/local/bin:/usr/bin:/bin",
                       "HOME": pwd.getpwuid(os.geteuid()).pw_dir})
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return _uncertain_launch(path, receipt)
        return receipt


@contextmanager
def _transition_scope(state_dir, *, exclusive=False):
    """Cooperating writers share the existing private directory inode.

    Never wait while holding other locks. Exclusive mode also serializes
    local terminal receipt compaction. It proves neither legacy coverage nor admission.
    """
    _private_state(state_dir)
    fd = os.open(state_dir, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    live = True
    try:
        def check():
            if not live:
                raise RuntimeError("worker fence expired")
            _private_state(state_dir)
            info = os.fstat(fd)
            if (not os.path.samestat(info, state_dir.lstat())
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PermissionError("worker fence identity changed")
            return True

        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        check()
        yield check
        check()
    finally:
        live = False
        os.close(fd)


def worker(application, request_id, *, state_dir=STATE_DIR,
           resolve=resolve_deployment, jobs=None):
    """Fence even a previously accepted worker before any claim or write."""
    with _transition_scope(state_dir):
        return _run_worker(application, request_id, state_dir=state_dir, resolve=resolve, jobs=jobs)


def _run_worker(application, request_id, *, state_dir, resolve, jobs):
    lock_path = state_dir / (".request-lock-" + _request_path(request_id, state_dir).stem)
    if lock_path.is_symlink():
        raise PermissionError("symlink worker lock denied")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise PermissionError("untrusted worker lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt = request_status(application, request_id, state_dir=state_dir,
                                 resolve=resolve, worker_claim=True)
        if receipt["state"] != "accepted":
            raise PermissionError("deployment worker already claimed")
        if receipt.get("declaration_sha256") != _declaration_digest(_eligible(application, resolve=resolve)):
            _write_receipt(_request_path(request_id, state_dir), {
                **receipt, "state": "failed", "phase": "terminal", "mutated": False,
                "reason": "revision_mismatch", "exit_code": None, "finished_at": evidence.stamp()})
            raise PermissionError("deployment declaration changed since acceptance")
        receipt.update(state="running", worker_at=evidence.stamp(),
                       phase="preflight")
        _write_receipt(_request_path(request_id, state_dir), receipt)
        try:
            canary_deploy.publication_checks()
            result = run(application, request_id=request_id, state_dir=state_dir, resolve=resolve,
                             expected_revision=receipt["revision"],
                             expected_declaration_sha256=receipt["declaration_sha256"], jobs=jobs)
            if result.get("cleanup_pending"):
                return result
            receipt["state"] = result["state"]
            receipt["exit_code"] = result["exit_code"]
        except (OSError, ValueError, RuntimeError) as exc:
            pending = _read_pending(state_dir, application)
            if pending and pending["request_id"] == request_id:
                return {**receipt, "cleanup_pending": True}
            receipt.update(state="failed", reason=evidence.failure(exc), mutated=False,
                           exit_code=None)
        receipt["phase"] = "terminal"
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        _write_receipt(_request_path(request_id, state_dir), receipt)
        return receipt
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("preview", "status", "run", "worker"))
    parser.add_argument("application")
    parser.add_argument("request_id", nargs="?")
    args = parser.parse_args(argv)
    if args.action == "worker":
        if args.request_id is None:
            parser.error("worker requires request_id")
        result = worker(args.application, args.request_id)
    elif args.action == "run":
        parser.error("unmanaged run retired; use the typed deployment broker")
    else:
        result = {"preview": preview, "status": status}[args.action](args.application)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
