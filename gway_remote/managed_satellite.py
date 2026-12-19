"""Converge the existing Watchtower relay transport for an authorized satellite.

Only the signed managed-bootstrap completion calls this root-local operation.
The existing relay private key never leaves Watchtower. No gateway restart,
new service, new execution principal or arbitrary SSH command is introduced.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import tempfile

from .bootstrap_collector import SOURCES
from .bootstrap_script import REMOTE_ONLY_PROFILE
from .watchtower_enrollment_ledger import DEVICE
from .host_identity import validate_public_key
from .watchtower_enrollment_ledger import EnrollmentRejected
from .watchtower_exec_service import CONFIG
from .watchtower_relay_public_key import _config_nodes, export_public_key


GATEWAY_ROOT = Path("/opt/gway-mcp")


def relay_public_key():
    """Reuse the gateway's existing audited relay key."""
    return export_public_key("gway-001")["public_key"]


def _atomic_write(path, raw, info, *, create=False):
    fd, name = tempfile.mkstemp(prefix=".managed-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            os.link(name, path)  # Never overwrite another existing pin.
        else:
            os.replace(name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def _gateway_probe_source():
    """Resolve the existing root-managed gateway release, not enrollment code.

    The enrollment installer deliberately restricts its files to root. The
    gateway service must execute its own readable, reviewed runtime instead.
    Resolve the activation symlink once to avoid mixing releases in a probe.
    """
    releases = GATEWAY_ROOT / "releases"
    current = GATEWAY_ROOT / "current"
    for directory in (GATEWAY_ROOT, releases):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe gateway release directory")
    link = current.lstat()
    if not stat.S_ISLNK(link.st_mode) or link.st_uid != 0:
        raise PermissionError("unsafe gateway release activation")
    release = current.resolve(strict=True)
    if release.parent != releases or not re.fullmatch(r"[0-9a-f]{40}", release.name):
        raise PermissionError("unsafe gateway release target")
    for directory in (release, release / "gway_remote"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe gateway runtime directory")
    for filename in ("__init__.py", "watchtower_exec_service.py", "watchtower_exec_transport.py"):
        info = (release / "gway_remote" / filename).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe gateway runtime module")
    return release


def _probe(entry, uid):
    """Run the canonical limits RPC as the actual gateway identity, not root."""
    account = pwd.getpwuid(uid)
    service_user = subprocess.run(
        ["systemctl", "show", "gway-mcp-gateway.service", "-p", "User", "--value"],
        check=True, capture_output=True, text=True, timeout=5,
    ).stdout.strip()
    if service_user != account.pw_name or uid == 0:
        raise PermissionError("relay identity does not belong to gateway service")
    source = str(_gateway_probe_source())
    script = (
        "import sys,json; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
        "from gway_remote.watchtower_exec_service import CheckedNodeTransport; "
        "from gway_remote.watchtower_exec_transport import SSHTransport; "
        "data=json.load(sys.stdin); "
        "print(json.dumps(SSHTransport(CheckedNodeTransport(data['entry']).node)"
        ".invoke(data['request'])))"
    )
    request = {"operation": "limits", "node": entry["node"], "request_id": secrets.token_hex(16)}
    result = subprocess.run(
        ["runuser", "-u", account.pw_name, "--", "/usr/bin/python3", "-I", "-c", script, source],
        input=json.dumps({"entry": entry, "request": request}), capture_output=True,
        text=True, check=True, timeout=25,
    )
    reply = json.loads(result.stdout)
    if (reply.get("node") != entry["node"] or reply.get("request_id") != request["request_id"]
            or type(reply.get("concurrent_jobs_per_node")) is not int
            or reply["concurrent_jobs_per_node"] < 1):
        raise EnrollmentRejected("restricted relay unavailable")


def prepare_transport(ledger, secret, device, public_key, host_key, *, config=CONFIG, probe=_probe,
                      profile=None):
    """Stage exact pin and verify transport; eligibility is committed separately.

    A failed attempt may leave an inert, identity-bound pin, but never grants
    execution. Other node entries and keys are unchanged. A mismatch is an
    explicit operator repair, not a silent host-key rotation.
    """
    if profile == REMOTE_ONLY_PROFILE:
        allowed = isinstance(device, str) and DEVICE.fullmatch(device) and device != "gway-001"
        session_identity = ledger.remote_only_session_identity
    elif profile is None:
        allowed = device in SOURCES
        session_identity = ledger.collector_session_identity
    else:
        raise PermissionError("unsupported managed transport profile")
    if os.geteuid() != 0 or not allowed:
        raise PermissionError("managed transport authorization required")
    host_key = validate_public_key(host_key)
    config = Path(config)
    parent = config.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise PermissionError("unsafe execution configuration directory")
    lock = os.open(config.parent / ".managed-satellite.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError("unsafe admission lock")
        fcntl.flock(lock, fcntl.LOCK_EX)
        if session_identity(secret, device, public_key) != host_key:
            raise EnrollmentRejected("managed satellite identity changed")
        with ledger._connect() as db:
            row = db.execute("SELECT address FROM devices WHERE device=? AND public_key=? AND state='active'",
                             (device, public_key)).fetchone()
        if row is None:
            raise EnrollmentRejected("managed satellite identity unavailable")
        import ipaddress
        address = ipaddress.ip_interface(row["address"])
        if address.version != 4 or address.network.prefixlen != 32 or address.ip not in ledger.network:
            raise ValueError("invalid enrolled tunnel address")
        original = config.read_bytes()
        entries = _config_nodes(config)
        source = next((entry for entry in entries if entry["node"] == "gway-001"), None)
        if source is None or source["remote_user"] != "gway-relay":
            raise PermissionError("existing restricted relay required")
        # Validate and reuse the existing private gateway identity, without
        # reading its bytes into this process or copying it to the appliance.
        export_public_key("gway-001", config=config)
        identity = Path(source["identity_file"])
        key_info = identity.lstat()
        known = Path(source["known_hosts"])
        known_info = known.lstat()
        if (not stat.S_ISREG(known_info.st_mode) or known_info.st_uid != key_info.st_uid
                or known_info.st_mode & 0o077):
            raise PermissionError("unsafe existing host pin")
        known_parent = known.parent.lstat()
        if (not stat.S_ISDIR(known_parent.st_mode) or known_parent.st_uid != key_info.st_uid
                or known_parent.st_mode & 0o077):
            raise PermissionError("unsafe host pin directory")
        fingerprint = hashlib.sha256(base64.b64decode(host_key.split()[1], validate=True)).hexdigest()
        existing = [entry for entry in entries if entry["node"] == device]
        if len(existing) > 1:
            raise EnrollmentRejected("ambiguous managed satellite")
        if existing:
            entry = existing[0]
            if (entry["address"] != str(address.ip) or entry["host_key_sha256"] != fingerprint
                    or entry["ssh_host_alias"] != device or entry["remote_user"] != "gway-relay"
                    or entry["identity_file"] != str(identity)):
                raise EnrollmentRejected("existing transport differs; explicit repair required")
        else:
            pin = known.parent / (device + ".known_hosts")
            raw = (device + " " + host_key + "\n").encode("ascii")
            if os.path.lexists(pin):
                pin_info = pin.lstat()
                if (not stat.S_ISREG(pin_info.st_mode) or pin_info.st_uid != known_info.st_uid
                        or pin_info.st_mode & 0o077 or pin.read_bytes() != raw):
                    raise EnrollmentRejected("existing host pin differs")
            else:
                _atomic_write(pin, raw, known_info, create=True)
            entry = {"node": device, "address": str(address.ip), "ssh_host_alias": device,
                     "known_hosts": str(pin), "identity_file": str(identity),
                     "host_key_sha256": fingerprint, "remote_user": "gway-relay"}
        probe(entry, key_info.st_uid)
        if session_identity(secret, device, public_key) != host_key:
            raise EnrollmentRejected("managed satellite identity changed")
        if not existing:
            new = (json.dumps({"enabled": True, "nodes": entries + [entry]}, sort_keys=True) + "\n").encode()
            if len(new) > 4096 or len(entries) >= 32 or config.read_bytes() != original:
                raise EnrollmentRejected("execution configuration changed")
            _atomic_write(config, new, config.lstat())
        return entry
    finally:
        os.close(lock)
