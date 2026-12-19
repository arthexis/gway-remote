"""Opt-in synthetic FCM acceptance, on the single gway-001 USB canary."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import stat
import subprocess
import tempfile
import time
from urllib.request import build_opener, HTTPSHandler, ProxyHandler

from . import android_canary_field as field
from .activity_feed_canary import session
from .activity_feed_cli import HTTPSPublisher, NoRedirect, route_binding
from .activity_feed_outbox import Outbox
from .android_canary_provision import validate_artifact
from .android_feed_canary import TEST, _cleanup_seed, _require_empty_seed, pipe_bundle, tunnel
from .mobile_feed_push import FcmSender

PROJECT = "gway-remote"
PR = 986
TEXT = "Exact configured lab message"


def credential_file(path):
    path = Path(path)
    if path != path.resolve(strict=True):
        raise PermissionError("lab_sender_path_not_private")
    info = path.lstat()
    parent = path.parent.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or not 1 <= info.st_size <= 65536 or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077):
        raise PermissionError("lab_sender_path_not_private")
    return path


def publish_once(state):
    """Reuse the real publisher/outbox, but never a production destination."""
    writer_file = state["queue"] / "lab-writer"
    with open(writer_file, "x", encoding="ascii", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        f.write(state["writer"])
    cfg = {"endpoint": f"https://127.0.0.1:{state['port']}/api/feed/events", "source": state["source"],
           "node": "gway-001", "principal": state["principal"], "token_file": str(writer_file)}
    opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(
        context=ssl.create_default_context(cafile=str(state["cert"]))))
    box = Outbox(state["queue"] / "outbox", binding=route_binding(cfg))
    event = {"specversion": "1.0", "source": state["source"], "id": "watch-lab-" + secrets.token_hex(12),
             "type": state["event_type"], "time": datetime.now(timezone.utc).isoformat(),
             "data": {"title": "MUD watch", "summary": TEXT, "node": "gway-001",
                      "category": "notification", "severity": "info"}}
    box.enqueue(event)
    if box.flush(HTTPSPublisher(cfg, opener=opener))["delivered"] != 1:
        raise RuntimeError("lab_publish_not_confirmed")
    if len(state["store"].list_after()["items"]) != 1:
        raise RuntimeError("lab_feed_receipt_count")


class OneAttempt:
    def __init__(self, sender):
        self.sender = sender
        self.attempts = 0
        self.accepted = False

    def __call__(self, token, binding):
        if self.attempts:
            return "retry"  # No second network send, even after an unknown response.
        self.attempts = 1
        outcome = self.sender(token, binding)
        self.accepted = outcome == "sent"
        return outcome


def instrument_once(serial, state):
    argv = ["adb", "-s", serial, "shell", "am", "instrument", "-w", "-r",
            "-e", "gway_feed_usb", "push-v1", "-e", "class", TEST, f"{field.TEST}/{field.RUNNER}"]
    # Avoid unbounded pipe output and never emit Android instrumentation logs.
    with tempfile.TemporaryFile(dir=state["queue"]) as result:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=result, stderr=subprocess.STDOUT)
        try:
            start = time.monotonic()
            while not state["push_ready"]():
                if proc.poll() is not None or time.monotonic() - start >= 30:
                    raise RuntimeError("lab_registration_not_confirmed")
                time.sleep(0.2)
            published = time.monotonic()
            publish_once(state)
            if proc.wait(timeout=105):
                raise RuntimeError("lab_instrumentation_failed")
            result.seek(0)
            output = result.read(16385)
            if (len(output) > 16384 or b"OK (1 test)" not in output or
                    b"INSTRUMENTATION_CODE: -1" not in output or b"FAILURES" in output):
                raise RuntimeError("lab_notification_not_confirmed")
            return round((time.monotonic() - published) * 1000)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=8)


def run(*, pr, sha, run_id, directory, volumes, adc):
    if pr != PR or socket.gethostname().split(".")[0] != "gway-001" or os.geteuid() == 0:
        raise PermissionError("lab_owner_or_target_mismatch")
    validate_artifact(pr=pr, sha=sha, run_id=run_id, directory=directory, firebase_lab=True)
    adc = credential_file(adc)
    sender = OneAttempt(FcmSender(PROJECT, package=field.APP, credentials_file=adc))
    binding = secrets.token_hex(16)
    with session(*volumes, lab_sender=sender, lab_binding=binding) as state:
        serial = field.usb()
        field.device_ready(serial, wake=False)
        before = field.adb(serial, "shell", "pm", "path", field.PRODUCTION)
        if not before.startswith("package:"):
            raise RuntimeError("production_package_baseline_unknown")
        try:
            with field.keep_usb_screen_on(serial):
                field.install(serial, directory, allow_canary_reset=False)
                field.device_ready(serial, wake=False)
                _require_empty_seed(serial)
                with tunnel(serial):
                    try:
                        pipe_bundle(serial, reader=state["reader"], der=state["der"], binding=binding)
                        elapsed = instrument_once(serial, state)
                    finally:
                        try:
                            for package in (field.APP, field.TEST):
                                field.adb(serial, "shell", "am", "force-stop", package, timeout=10)
                        finally:
                            _cleanup_seed(serial)
        finally:
            if field.adb(serial, "shell", "pm", "path", field.PRODUCTION) != before:
                raise RuntimeError("production_package_path_changed")
        if sender.attempts != 1 or not sender.accepted:
            raise RuntimeError("lab_fcm_acceptance_unconfirmed")
    return {"status": "passed", "mode": "synthetic-fcm-warm", "source_sha": sha,
            "run_id": run_id, "notification_visible": True, "fcm_sends_accepted": 1,
            "publish_to_instrumentation_done_ms": elapsed,
            "production_package_unchanged": True, "temporary_session": "removed"}


def main(argv=None):
    p = argparse.ArgumentParser(description="Reviewed single Galaxy FCM test")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--run-id", type=int, required=True)
    p.add_argument("--artifact-dir", type=Path, required=True)
    args = p.parse_args(argv)
    root = Path.home() / ".local/state/gway-remote/feed-canary-volumes"
    adc = Path.home() / ".config/gway-remote/fcm-lab/adc.json"
    try:
        report = run(pr=args.pr, sha=args.sha, run_id=args.run_id, directory=args.artifact_dir,
                     volumes=tuple(root / name for name in ("central", "producer", "backup")), adc=adc)
    except Exception:
        print(json.dumps({"status": "blocked", "reason": "lab_preflight_or_acceptance_failed"}))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
