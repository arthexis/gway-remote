"""Private credential handoff inside the existing enrollment service.

The Collector owner separately authorizes the source. No token generation,
Collector mutation, remote execution grant or secret in SQLite/logs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from .watchtower_enrollment_ledger import EnrollmentRejected

SOURCE = "gway-003"
ENDPOINT = "https://collector.gelectriic.com/api/replication"
NAMESPACE = "gway-collector-bootstrap-v1"


def load_staged_config(ledger, device):
    """Read only the explicitly staged, root-private source credential."""
    if device != SOURCE:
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
    return parse_config(raw)


def parse_config(raw):
    # Python 3.10 Watchtower: accept the exact canonical simple TOML emitted
    # by the Collector owner's handoff, not arbitrary TOML or secret fields.
    if len(raw) > 4096:
        raise ValueError("invalid staged Collector configuration")
    match = re.fullmatch(
        r'\[forwarder\]\nsource_id = "gway-003"\nendpoint = "https://collector\.gelectriic\.com/api/replication"\ntoken = "([A-Za-z0-9_-]{32,128})"\n',
        raw.decode("ascii"),
    )
    if not match:
        raise ValueError("invalid staged Collector configuration")
    return {"source_id": SOURCE, "endpoint": ENDPOINT, "token": match.group(1)}


def stage_config(ledger, device, raw):
    """Privileged operator import via stdin. Never overwrite or mint a token."""
    if os.geteuid() != 0 or device != SOURCE:
        raise PermissionError("Collector staging requires enrollment owner")
    parse_config(raw)
    parent = ledger.path.parent
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe credential directory")
    path = parent / (device + "-forwarder.toml")
    if os.path.lexists(path):
        if load_staged_config(ledger, device) != parse_config(raw):
            raise PermissionError("different credential already staged")
        return
    fd, name = tempfile.mkstemp(prefix=".collector-stage-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, path)
        directory = os.open(parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def signed_message(secret, device, public_key):
    return (NAMESPACE + "\n" + secret + "\n" + device + "\n" + public_key + "\n").encode("ascii")


def authorized_config(ledger, secret, device, public_key, signature):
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
            input=signed_message(secret, device, public_key),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if verified.returncode != 0:
            raise EnrollmentRejected("Collector provisioning rejected")
    # Recheck session and current attestation after external verification.
    if ledger.collector_session_identity(secret, device, public_key) != host_key:
        raise EnrollmentRejected("Collector provisioning rejected")
    return load_staged_config(ledger, device)
