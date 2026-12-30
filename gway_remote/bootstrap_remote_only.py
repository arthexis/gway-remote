"""Profile-bound remote-only completion proof; no Collector authority."""
from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile

from .bootstrap_script import REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE, remote_revision
from .host_identity import validate_public_key
from .watchtower_enrollment_ledger import EnrollmentRejected

NAMESPACE = "gway-remote-only-bootstrap-v1"


def signed_message(secret, device, public_key, client_sha256, profile=REMOTE_ONLY_PROFILE):
    if profile not in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE):
        raise EnrollmentRejected("invalid completion profile")
    return ("\n".join((NAMESPACE + "-complete", profile,
                       remote_revision(profile), client_sha256, secret, device, public_key)) + "\n").encode("ascii")


def verify_host_proof(ledger, secret, device, public_key, signature):
    """Verify possession of the enrolled SSH host key, then recheck its binding."""
    session = ledger.bootstrap_session(secret)
    profile = session.get("profile")
    if profile not in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE):
        raise EnrollmentRejected("invalid completion profile")
    identity = ledger.preconnected_session_identity if profile == PRECONNECTED_PROFILE else ledger.remote_only_session_identity
    host_key = validate_public_key(identity(secret, device, public_key))
    if not isinstance(signature, str) or not 1 <= len(signature) <= 2048:
        raise EnrollmentRejected("remote-only completion rejected")
    with tempfile.TemporaryDirectory(prefix="gway-remote-proof-") as folder:
        allowed = Path(folder) / "allowed"
        proof = Path(folder) / "signature"
        allowed.write_text(device + " " + host_key + "\n", encoding="ascii")
        proof.write_text(signature, encoding="ascii")
        verified = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", device,
             "-n", NAMESPACE, "-s", str(proof)],
            input=signed_message(secret, device, public_key, session["client_sha256"], profile),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if verified.returncode != 0:
            raise EnrollmentRejected("remote-only completion rejected")
    if identity(secret, device, public_key) != host_key:
        raise EnrollmentRejected("remote-only completion rejected")
    return host_key
