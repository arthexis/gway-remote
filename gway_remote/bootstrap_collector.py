"""Private credential handoff inside the existing enrollment service.

The Collector owner separately authorizes the source. No token generation,
Collector mutation, remote execution grant or secret in SQLite/logs.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from .watchtower_enrollment_ledger import EnrollmentRejected

SOURCES = frozenset(("gway-003", "gway-006"))
ENDPOINT = "https://collector.gelectriic.com/api/replication"
NAMESPACE = "gway-collector-bootstrap-v1"


class CollectorLookupUnavailable(RuntimeError):
    """The configured Collector route did not return a usable response."""


def load_staged_config(ledger, device):
    """Read only the explicitly staged, root-private source credential."""
    if device not in SOURCES:
        raise EnrollmentRejected("Collector provisioning rejected")
    parent = ledger.path.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe credential directory")
    path = parent / (device + "-forwarder.toml")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError("unsafe credential file")
        raw = stream.read(4097)
    return parse_config(raw, device)


def parse_config(raw, device):
    # Python 3.10 Watchtower: accept the exact canonical simple TOML emitted
    # by the Collector owner's handoff, not arbitrary TOML or secret fields.
    if device not in SOURCES or len(raw) > 4096:
        raise ValueError("invalid staged Collector configuration")
    match = re.fullmatch(
        r'\[forwarder\]\nsource_id = "(gway-003|gway-006)"\nendpoint = "https://collector\.gelectriic\.com/api/replication"\ntoken = "([A-Za-z0-9_-]{32,128})"\n',
        raw.decode("ascii"),
    )
    if not match or match.group(1) != device:
        raise ValueError("invalid staged Collector configuration")
    return {"source_id": device, "endpoint": ENDPOINT, "token": match.group(2)}


def stage_config(ledger, device, raw):
    """Privileged operator import via stdin. Never overwrite or mint a token."""
    if os.geteuid() != 0 or device not in SOURCES:
        raise PermissionError("Collector staging requires enrollment owner")
    parse_config(raw, device)
    parent = ledger.path.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe credential directory")
    path = parent / (device + "-forwarder.toml")
    if os.path.lexists(path):
        if load_staged_config(ledger, device) != parse_config(raw, device):
            raise PermissionError("different credential already staged")
        return
    fd, name = tempfile.mkstemp(prefix=".collector-stage-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            if load_staged_config(ledger, device) != parse_config(raw, device):
                raise PermissionError("different credential already staged")
            return
        directory = os.open(parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def ensure_staged_config(ledger, device):
    """Fetch an approved source over the private Collector SSH route on cache miss."""
    try:
        load_staged_config(ledger, device)
        return
    except FileNotFoundError:
        if not ledger.path.parent.is_dir():
            raise
    try:
        result = subprocess.run(
            ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ConnectTimeout=5", "-o", "IdentitiesOnly=yes", "-o", "ClearAllForwardings=yes",
             "-o", "ControlPath=none", "gway-collector-enrollment", "enrollment-token", device],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise CollectorLookupUnavailable("Collector credential lookup unavailable") from None
    if result.returncode or not re.fullmatch(rb"[A-Za-z0-9_-]{32,128}\n", result.stdout):
        raise CollectorLookupUnavailable("Collector credential lookup unavailable")
    token = result.stdout[:-1].decode("ascii")
    raw = f'[forwarder]\nsource_id = "{device}"\nendpoint = "{ENDPOINT}"\ntoken = "{token}"\n'
    stage_config(ledger, device, raw.encode("ascii"))


def signed_message(secret, device, public_key, *, completion=False):
    return (NAMESPACE + ("-complete" if completion else "") + "\n" + secret + "\n" + device + "\n" + public_key + "\n").encode("ascii")


def verify_host_proof(ledger, secret, device, public_key, signature, *, completion=False):
    host_key = ledger.collector_session_identity(secret, device, public_key)
    if not isinstance(signature, str) or not 1 <= len(signature) <= 2048:
        raise EnrollmentRejected("Collector provisioning rejected")
    from .host_identity import validate_public_key
    host_key = validate_public_key(host_key)
    with tempfile.TemporaryDirectory(prefix="gway-collector-proof-") as folder:
        allowed = Path(folder) / "allowed"
        proof = Path(folder) / "signature"
        allowed.write_text(device + " " + host_key + "\n")
        proof.write_text(signature, encoding="ascii")
        verified = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", device,
             "-n", NAMESPACE, "-s", str(proof)],
            input=signed_message(secret, device, public_key, completion=completion),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if verified.returncode != 0:
            raise EnrollmentRejected("Collector provisioning rejected")
    # Recheck session and current attestation after external verification.
    if ledger.collector_session_identity(secret, device, public_key) != host_key:
        raise EnrollmentRejected("Collector provisioning rejected")
    return host_key


def authorized_config(ledger, secret, device, public_key, signature):
    # Keep credential handoff narrower than generic managed enrollment.
    from .bootstrap_script import MANAGED_SATELLITE_PROFILES
    session = ledger.bootstrap_session(secret)
    if (device not in SOURCES or session.get("device") != device
            or session.get("profile") not in MANAGED_SATELLITE_PROFILES):
        raise EnrollmentRejected("Collector provisioning rejected")
    verify_host_proof(ledger, secret, device, public_key, signature)
    return load_staged_config(ledger, device)
