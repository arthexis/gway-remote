"""Shared immutable remote-only recipe and signed stage receipt contract."""
from __future__ import annotations

import json
import re

PROFILE = "remote-only-v1"
NAMESPACE = "gway-remote-only-bootstrap-v1"
STAGES = ("wireguard", "package", "user_manager", "restricted_relay", "receiver")


def supports_node(device):
    # The controller has separate provisioning and must never use this path.
    return isinstance(device, str) and re.fullmatch(r"gway-[0-9]{3}", device) is not None and device != "gway-001"


def validate_receipt(revision, stages, *, complete):
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("invalid remote-only revision")
    if type(stages) is not list or stages != (list(STAGES) if complete else []):
        raise ValueError("invalid remote-only stages")


def proof_message(secret, device, public_key, revision, stages, *, complete):
    from .wireguard_enrollment_contract import validate_enrollment

    validate_enrollment({"device": device, "public_key": public_key, "token": secret})
    if not supports_node(device):
        raise ValueError("invalid remote-only target")
    validate_receipt(revision, stages, complete=complete)
    return (NAMESPACE + "\n" + ("complete" if complete else "relay") + "\n" + secret + "\n"
            + device + "\n" + public_key + "\n" + PROFILE + "\n" + revision + "\n"
            + json.dumps(stages, separators=(",", ":")) + "\n").encode("ascii")
