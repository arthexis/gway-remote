"""Transactional mobile API deployment, with injectable side effects for testing."""
import hashlib
import json
import os
import pathlib
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

from .deployment_sound import DeploymentSound


SERVICE = "gway-remote-mobile-api.service"
HEALTH_ATTEMPTS = 15
HEALTH_URL = "http://10.90.0.2:8765/api/v1/health"
EXECUTABLE = "/usr/local/bin/gway-remote"


def run(*args):
    subprocess.run(args, check=True)


def health(token, *, attempts=HEALTH_ATTEMPTS, pause=time.sleep, request=None):
    """Return the one-based attempt on authenticated success, otherwise raise."""
    if request is None:
        request = urllib.request.urlopen
    saved = 0.0
    for index in range(attempts):
        refused = False
        try:
            req = urllib.request.Request(HEALTH_URL, headers={"Authorization": "Bearer " + token})
            with request(req, timeout=2) as response:
                data = json.load(response)
            if data == {"status": "ok", "api": "gway-remote/v1"}:
                return index + 1
        except OSError as exc:
            refused = isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)
        except (ValueError, KeyError):
            pass
        if index + 1 < attempts:
            delay = 1.0
            # Redistribute only refused connections. Keep all 14 seconds of
            # scheduled waits and never accelerate a response from the API.
            if attempts == HEALTH_ATTEMPTS:
                if index < 8 and refused:
                    delay = 0.5
                    saved += 0.5
                elif index >= HEALTH_ATTEMPTS - 5:
                    delay += saved / 4
            pause(delay)
    raise RuntimeError("Authenticated mobile API health check failed")



def local_api_token(*, service=SERVICE, execute=subprocess.run):
    """Read the existing service's EnvironmentFile without logging credentials."""
    result = execute(
        ["systemctl", "--user", "show", service, "--property=EnvironmentFiles", "--value"],
        check=True, capture_output=True, text=True,
    )
    # systemctl reports entries as /path/to/file (ignore_errors=no).
    entries = result.stdout.strip()
    paths = re.findall(r"(/[^\s()]+)\s*\(ignore_errors=(?:yes|no)\)", entries)
    if len(paths) != 1:
        raise RuntimeError("Expected one existing mobile API EnvironmentFile")
    path = pathlib.Path(paths[0])
    if not path.is_file():
        raise RuntimeError("Mobile API EnvironmentFile unavailable")
    values = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = shlex.split(line, comments=True)
        if len(parts) != 1 or "=" not in parts[0]:
            continue
        key, value = parts[0].split("=", 1)
        if key == "GWAY_REMOTE_API_TOKEN":
            values.append(value)
    if len(values) != 1 or not values[0]:
        raise RuntimeError("Existing mobile API credential unavailable or ambiguous")
    return values[0]


def _snapshot(path):
    """Capture regular-file bytes and the metadata restored by this installer."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise RuntimeError("Invalid deployment executable")
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(128 * 1024), b""):
            checksum.update(chunk)
        current = path.lstat()
        if (not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns
                or info.st_size != current.st_size or info.st_mtime_ns != current.st_mtime_ns):
            raise RuntimeError("Deployment executable changed during inspection")
    return checksum.digest(), info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def _require_original(path, original):
    if _snapshot(path) != original:
        raise RuntimeError("Deployment executable differs from original bytes or metadata")


def deploy(*, token, install, execute=run, probe=health, executable=EXECUTABLE,
           runtime=None, backup_dir=None, notify=None, revision=None, record_verified=None):
    if not token:
        raise ValueError("GWAY_REMOTE_API_TOKEN must be configured")
    runtime = pathlib.Path(runtime or f"/run/user/{os.getuid()}")
    if not (runtime / "bus").is_socket():
        raise RuntimeError("Systemd user bus unavailable")
    executable = pathlib.Path(executable)
    if not executable.is_file():
        raise RuntimeError("Installed executable is missing")

    notify = notify if notify is not None else DeploymentSound("gway-remote", revision=revision)

    # This local installer owns rollback evidence, unlike the remote broker.
    import uuid
    from datetime import datetime, timezone
    import socket
    feed_attempt = uuid.uuid4().hex

    def emit(event):
        try:
            from .activity_feed_hooks import publish, deployment
            # Broker owns ordinary dispatch receipts; this hook adds local
            # rollback evidence only, avoiding duplicate deployment stories.
            if event.startswith("rollback-"):
                state = event.replace("-", "_")
                publish(lambda source: deployment(source, repository="arthexis/gway-remote",
                    node=socket.gethostname().split(".")[0], attempt=feed_attempt,
                    state=state, at=datetime.now(timezone.utc).isoformat()))
        except Exception:
            pass
        try:
            notify(event)
        except Exception:
            pass

    def systemctl(*args):
        execute("systemctl", "--user", *args)

    def timestamp():
        try:
            return time.monotonic_ns()
        except Exception:
            return None

    def duration(start, end):
        if start is None or end is None or end < start:
            return None
        return (end - start) // 1_000_000

    def check_api(phase):
        # Measure only the service check. Later file and receipt checks can still fail.
        started = timestamp()
        probing = phase == "noop"
        boundary = started if probing else None
        attempts = None
        wait_ms = None

        def pause(seconds):
            nonlocal wait_ms
            wait_ms += int(seconds * 1000)
            time.sleep(seconds)

        healthy = False
        try:
            if not probing:
                systemctl("restart", SERVICE)
                systemctl("is-active", "--quiet", SERVICE)
                boundary = timestamp()
                probing = True
            if probe is health:
                wait_ms = 0
                result = probe(token, pause=pause)
            else:
                result = probe(token)
            healthy = True
            if type(result) is int and 1 <= result <= HEALTH_ATTEMPTS:
                attempts = result
        finally:
            try:
                ended = timestamp()
                service_end = boundary if probing else ended
                print("controller_api_check " + json.dumps({
                    "phase": phase, "elapsed_ms": duration(started, ended), "healthy": healthy,
                    "service_ms": None if phase == "noop" else duration(started, service_end),
                    "probe_ms": duration(boundary, ended) if probing else None,
                    "probe_attempts": attempts, "scheduled_wait_ms": wait_ms,
                }), file=sys.stderr, flush=True)
            except Exception:
                # Diagnostics must never trigger or suppress rollback.
                pass

    # The caller's environment is used by subprocess commands in the workflow.
    old_runtime = {key: os.environ.get(key) for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
    os.environ.update({"XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"})
    try:
        systemctl("is-active", "--quiet", SERVICE)
        with tempfile.TemporaryDirectory(dir=backup_dir) as temp:
            backup = pathlib.Path(temp) / "previous"
            original = _snapshot(executable)
            original_digest, uid, gid, mode = original
            execute("sudo", "-n", "cp", "-p", str(executable), str(backup))
            execute("sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(backup))
            if _snapshot(backup)[0] != original_digest:
                raise RuntimeError("Deployment backup differs from original executable")
            _require_original(executable, original)
            changed = False
            try:
                changed = True
                emit("deploy-started")
                installed = install()
                if installed is False:
                    _require_original(executable, original)
                    try:
                        check_api("noop")
                    finally:
                        # A failed probe still fails deployment. Only disarm
                        # rollback after proving there is nothing to restore.
                        _require_original(executable, original)
                        changed = False
                    emit("deploy-skipped")
                    return
                activated = _snapshot(executable)
                emit("deploy-activated")
                check_api("activation")
                if _snapshot(executable) != activated:
                    raise RuntimeError("Installed executable changed during verification")
                if record_verified is not None:
                    record_verified(revision, activated[0].hex())
                emit("deploy-verified")
            except Exception as failure:
                emit("deploy-failed")
                if changed:
                    emit("rollback-started")
                    try:
                        if _snapshot(backup)[0] != original_digest:
                            raise RuntimeError("Deployment backup changed before restore")
                        execute("sudo", "-n", "install", "-m", format(mode, "04o"),
                                str(backup), str(executable))
                        execute("sudo", "-n", "chown", f"{uid}:{gid}", str(executable))
                        _require_original(executable, original)
                        check_api("rollback")
                        _require_original(executable, original)
                        emit("rollback-verified")
                    except Exception as rollback_error:
                        emit("rollback-failed")
                        raise RuntimeError(
                            f"Deployment failed ({failure}); rollback verification failed ({rollback_error})"
                        ) from failure
                raise
    finally:
        for key, value in old_runtime.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
