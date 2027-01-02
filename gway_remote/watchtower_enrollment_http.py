"""Loopback-only Watchtower enrollment HTTP presentation and service entrypoint.

The enrollment contract and error responses are unchanged. The standalone
client artifact stays in this package directory without importing it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bootstrap_script import MANAGED_PROFILES, REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE, SATELLITE_PROFILE, render_bootstrap_script
from .watchtower_enrollment_ledger import EnrollmentRejected
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .deferred_enrollment import DeferredPreparations
from .watchtower_enrollment_provisioner import Provisioner
from .wireguard_enrollment_contract import (
    InvalidEnrollment, MAX_REQUEST_BYTES, parse_host_identity_enrollment,
    validate_enrollment,
)


def make_handler(provisioner: Provisioner | None, *, public_url: str, wireguard_endpoint: str,
                 read_only_stage: bool = False, metadata_verifier=None,
                 deferred: DeferredPreparations | None = None):
    if deferred is not None:
        from .deferred_enrollment import PreparationRejected
    class Handler(BaseHTTPRequestHandler):
        server_version = "gway-remote-watchtower"
        sys_version = ""

        def log_message(self, *_args) -> None:
            return

        def _send(self, status: int, payload: dict) -> None:
            encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)

        def _script(self, secret: str, device: str, server_key: str,
                    *, repair_host_identity: bool = False, profile: str | None = None,
                    client_sha256: str | None = None, existing_public_key: str | None = None) -> bytes:
            """HTTPS-distributed stage-one script; never includes an invitation token."""
            # URL bearer characters are restricted by the route regexp.
            options = {}
            if profile in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE):
                from .managed_satellite import relay_public_key
                options["relay_public_key"] = relay_public_key()
                options["client_sha256"] = client_sha256
            if profile == PRECONNECTED_PROFILE:
                options.update(connectivity="existing-wireguard", existing_public_key=existing_public_key)
            return render_bootstrap_script(secret, device, server_key,
                                           repair_host_identity=repair_host_identity, profile=profile,
                                           **options)

        def _send_artifact(self, data: bytes, media_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self) -> None:
            from urllib.parse import urlsplit
            parsed_path = urlsplit(self.path)
            bootstrap_match = re.fullmatch(
                r"/v1/bootstrap/([A-Za-z0-9_-]{32,128})(/client\.py)?", parsed_path.path,
            )
            if bootstrap_match and not read_only_stage and provisioner is not None:
                try:
                    session = provisioner.ledger.bootstrap_session(bootstrap_match.group(1))
                    expected_query = "replace=true" if session["replace"] and not bootstrap_match.group(2) else ""
                    if parsed_path.query != expected_query or parsed_path.fragment:
                        raise EnrollmentRejected("bootstrap rejected")
                    if session["replace"]:
                        # No replacement transaction is implemented yet: never present a regular
                        # enrollment script as a valid replacement operation.
                        raise EnrollmentRejected("replacement bootstrap not yet supported")
                    from .native_package import PROFILE, archive_bytes
                    if session.get("profile") == PROFILE:
                        import base64
                        if bootstrap_match.group(2):
                            raise EnrollmentRejected("invalid Windows artifact")
                        archive = archive_bytes()
                        if hashlib.sha256(archive).hexdigest() != session["client_sha256"]:
                            raise EnrollmentRejected("Windows recipe changed")
                        key = subprocess.run(
                            ["wg", "show", "gway", "public-key"], check=True, timeout=5,
                            capture_output=True, text=True).stdout.strip()
                        self._send(200, dict(profile=PROFILE, device=session["device"],
                                             public_key=session["windows_public_key"],
                                             server_key=key, archive=base64.b64encode(archive).decode("ascii")))
                        return
                    options = {}
                    if session.get("profile") in (REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE):
                        client = Path(__file__).with_name("wireguard_satellite.py").read_bytes()
                        if hashlib.sha256(client).hexdigest() != session["client_sha256"]:
                            raise EnrollmentRejected("pinned bootstrap client unavailable")
                        options["client_sha256"] = session["client_sha256"]
                    if session.get("profile") == PRECONNECTED_PROFILE:
                        options["existing_public_key"] = session["existing_public_key"]
                    if bootstrap_match.group(2):
                        data = (client if options else
                                Path(__file__).with_name("wireguard_satellite.py").read_bytes())
                        self._send_artifact(data, "text/x-python; charset=utf-8")
                    else:
                        key = subprocess.run(
                            ["wg", "show", "gway", "public-key"], check=True,
                            capture_output=True, text=True,
                        ).stdout.strip()
                        self._send_artifact(
                            self._script(bootstrap_match.group(1), session["device"], key,
                                         repair_host_identity=session["repair_host_identity"],
                                         profile=session.get("profile"), **options),
                            "text/x-shellscript; charset=utf-8",
                        )
                except (EnrollmentRejected, OSError, ValueError, TypeError, KeyError, NotImplementedError, subprocess.SubprocessError):
                    self._send(404, {"error": "not_found"})
                return
            # Feature-gated; never active until an operator supplies the
            # separately protected sealing key and enables the deferred store.
            challenge = re.fullmatch(r"/v1/sd-preparations/([a-f0-9]{32})/challenge", self.path)
            if challenge and not read_only_stage and deferred is not None and self.command == "GET":
                try:
                    nonce = deferred.challenge(challenge.group(1))
                except PreparationRejected:
                    self._send(404, {"error": "not_found"})
                else:
                    self._send(200, {"challenge": nonce})
                return
            if self.path == "/health":
                self._send(200, {"ok": True, "service": "gway-remote-watchtower", "enrollment_url": public_url})
            else:
                self._send(404, {"error": "not_found"})

        do_HEAD = do_GET

        def _owner_metadata(self):
            # Independently verify the original bearer inside the root owner.
            from .node_metadata_mcp import MAX_METADATA_BYTES, apply_owner_metadata, decode_json
            from .mcp_bearer import BearerVerifier
            if read_only_stage or provisioner is None:
                self._send(404, {"error": "not_found"})
                return
            try:
                self.connection.settimeout(8)
                if (self.client_address[0] != "127.0.0.1"
                        or self.headers.get("Transfer-Encoding") is not None
                        or len(self.headers.get_all("Content-Length", [])) != 1
                        or len(self.headers.get_all("Authorization", [])) != 1
                        or len(self.headers.get_all("Content-Type", [])) != 1
                        or self.headers.get("Content-Type") != "application/json"
                        or any(self.headers.get(key) is not None for key in
                               ("Forwarded", "X-Forwarded-For", "X-Forwarded-Proto", "X-Real-IP"))):
                    raise PermissionError("invalid internal request")
                supplied = self.headers["Authorization"]
                if not supplied.startswith("Bearer ") or len(supplied) > 512:
                    raise PermissionError("owner credential required")
                size = int(self.headers["Content-Length"])
                if not 0 < size <= MAX_METADATA_BYTES:
                    raise ValueError("invalid size")
                verifier = metadata_verifier or BearerVerifier("/var/lib/gway-mcp-auth/credentials.sqlite3")
                verifier.owner_execution_principal(supplied[7:])
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError("truncated request")
                result = apply_owner_metadata(verifier, supplied[7:], decode_json(raw),
                                              ledger=provisioner.ledger.path)
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RecursionError):
                self._send(403, {"error": "metadata_update_rejected"})
            else:
                self._send(200, result)

        def do_POST(self) -> None:
            from .node_metadata_mcp import INTERNAL_PATH
            if self.path == INTERNAL_PATH:
                return self._owner_metadata()
            collector = re.fullmatch(
                r"/v1/bootstrap/([A-Za-z0-9_-]{32,128})/collector", self.path,
            )
            if collector:
                if read_only_stage or provisioner is None:
                    self._send(404, {"error": "not_found"})
                    return
                stage = "request_validation"
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4096:
                        raise ValueError("invalid request")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict) or set(data) != {"device", "public_key", "signature"}:
                        raise ValueError("invalid request")
                    device, public_key, secret = validate_enrollment(
                        {"device": data["device"], "public_key": data["public_key"],
                         "token": collector.group(1)})
                    stage = "session_binding"
                    session = provisioner.ledger.bootstrap_session(secret)
                    if session.get("profile") == REMOTE_ONLY_PROFILE:
                        raise EnrollmentRejected("Collector provisioning rejected")
                    stage = "host_proof_and_credential"
                    from .bootstrap_collector import authorized_config
                    config = authorized_config(provisioner.ledger, secret, device, public_key, data["signature"])
                    stage = "relay_key"
                    from .managed_satellite import relay_public_key
                    config["relay_public_key"] = relay_public_key()
                except (EnrollmentRejected, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
                    logging.getLogger(__name__).warning(
                        "collector bootstrap rejected: stage=%s category=%s", stage, type(exc).__name__)
                    self._send(403, {"error": "collector_provisioning_rejected"})
                else:
                    self._send(200, config)
                return
            claim = re.fullmatch(r"/v1/sd-preparations/([a-f0-9]{32})/claim", self.path)
            if claim and not read_only_stage and deferred is not None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1024:
                        raise ValueError("bad length")
                    data = json.loads(self.rfile.read(length))
                    if not isinstance(data, dict) or set(data) != {"challenge", "signature"}:
                        raise ValueError("invalid fields")
                    result = deferred.claim(claim.group(1), data["challenge"], data["signature"])
                except (ValueError, TypeError, KeyError):
                    self._send(400, {"error": "invalid_request"})
                except PreparationRejected:
                    self._send(403, {"error": "preparation_rejected"})
                else:
                    # Contains one secret URL: never log response body.
                    self._send(200, result)
                return
            completion = re.fullmatch(
                r"/v1/bootstrap/([A-Za-z0-9_-]{32,128})/complete", self.path,
            )
            if completion and not read_only_stage and provisioner is not None:
                stage = "request_validation"
                reply = {"complete": True}
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4096:
                        raise ValueError("bad request")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict) or set(data) not in ({"device", "public_key"}, {"device", "public_key", "profile"}, {"device", "public_key", "profile", "signature"}):
                        raise ValueError("bad request")
                    device, public_key, _session = validate_enrollment(
                        {"device": data["device"], "public_key": data["public_key"],
                         "token": completion.group(1)}
                    )
                    if "profile" in data:
                        if data["profile"] not in (SATELLITE_PROFILE, REMOTE_ONLY_PROFILE, PRECONNECTED_PROFILE, *MANAGED_PROFILES):
                            raise ValueError("bad profile")
                        if data["profile"] == PRECONNECTED_PROFILE:
                            if set(data) != {"device", "public_key", "profile", "signature"}:
                                raise ValueError("existing installation proof required")
                            stage = "session_binding"
                            session = provisioner.ledger.bootstrap_session(_session)
                            if session.get("profile") != PRECONNECTED_PROFILE or session["device"] != device:
                                raise EnrollmentRejected("existing installation profile mismatch")
                            from .bootstrap_remote_only import verify_host_proof
                            stage = "host_proof"
                            host_key = verify_host_proof(provisioner.ledger, _session, device, public_key, data["signature"])
                            stage = "installation_receipt"
                            provisioner.ledger.complete_preconnected_install(_session, device, public_key, host_key)
                            reply = {"complete": True, "profile": PRECONNECTED_PROFILE,
                                     "installer_revision": session["installer_revision"],
                                     "client_sha256": session["client_sha256"],
                                     "wireguard_enrolled": True, "runtime_configured": True,
                                     "transport_verified": False, "execution_eligibility": "unchanged",
                                     "execution_terminal": "unverified"}
                        elif data["profile"] == REMOTE_ONLY_PROFILE:
                            if set(data) != {"device", "public_key", "profile", "signature"}:
                                raise ValueError("remote-only proof required")
                            stage = "session_binding"
                            session = provisioner.ledger.bootstrap_session(_session)
                            if session.get("profile") != REMOTE_ONLY_PROFILE or session["device"] != device:
                                raise EnrollmentRejected("managed bootstrap profile mismatch")
                            from .bootstrap_remote_only import verify_host_proof
                            stage = "host_proof"
                            host_key = verify_host_proof(provisioner.ledger, _session, device, public_key, data["signature"])
                            stage = "runtime_receipt"
                            provisioner.ledger.record_remote_only_runtime(_session, device, public_key, host_key)
                            from .managed_satellite import prepare_transport
                            stage = "restricted_transport"
                            prepare_transport(provisioner.ledger, _session, device, public_key, host_key,
                                              profile=REMOTE_ONLY_PROFILE)
                            stage = "ledger_commit"
                            if not provisioner.ledger.complete_bootstrap(_session, device, public_key,
                                                                         profile=REMOTE_ONLY_PROFILE, managed_host_key=host_key):
                                raise EnrollmentRejected("remote-only completion rejected")
                            reply = {"complete": True, "profile": REMOTE_ONLY_PROFILE,
                                     "installer_revision": session["installer_revision"],
                                     "client_sha256": session["client_sha256"],
                                     "wireguard_enrolled": True, "runtime_configured": True,
                                     "transport_verified": True, "execution_eligibility": "eligible",
                                     "execution_terminal": "unverified"}
                        elif data["profile"] in MANAGED_PROFILES:
                            stage = "session_binding"
                            if provisioner.ledger.bootstrap_session(_session).get("profile") != data["profile"]:
                                raise EnrollmentRejected("managed bootstrap profile mismatch")
                            from .bootstrap_collector import verify_host_proof
                            from .managed_satellite import prepare_transport
                            stage = "host_proof"
                            host_key = verify_host_proof(provisioner.ledger, _session, device, public_key,
                                                         data.get("signature"), completion=True)
                            stage = "restricted_transport"
                            prepare_transport(provisioner.ledger, _session, device, public_key, host_key)
                            stage = "ledger_commit"
                            provisioner.ledger.complete_bootstrap(_session, device, public_key,
                                                                  profile=data["profile"], managed_host_key=host_key)
                        else:
                            if "signature" in data:
                                raise ValueError("unexpected managed proof")
                            provisioner.ledger.complete_bootstrap(_session, device, public_key, profile=data["profile"])
                    else:
                        provisioner.ledger.complete_bootstrap(completion.group(1), device, public_key)
                except (ValueError, TypeError, KeyError):
                    self._send(400, {"error": "invalid_request"})
                except (EnrollmentRejected, OSError, subprocess.SubprocessError, RuntimeError) as exc:
                    # Never log the URL, bearer, body, signature, exception text or subprocess output.
                    logging.getLogger(__name__).warning(
                        "bootstrap completion rejected: stage=%s category=%s", stage, type(exc).__name__)
                    self._send(403, {"error": "enrollment_rejected"})
                else:
                    self._send(200, reply)
                return
            if self.path != "/v1/enroll":
                self._send(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_REQUEST_BYTES:
                    raise InvalidEnrollment("invalid enrollment request")
                device, public_key, token, ssh_host_key, repair_host_identity = parse_host_identity_enrollment(self.rfile.read(length))
                if read_only_stage:
                    raise EnrollmentRejected("enrollment rejected")
                if provisioner is None:
                    raise RuntimeError("Watchtower provisioner is unavailable")
                if repair_host_identity:
                    enrollment = provisioner.repair_host_identity(
                        device, public_key, token, ssh_host_key=ssh_host_key,
                    )
                else:
                    enrollment = (provisioner.enroll(device, public_key, token, ssh_host_key=ssh_host_key)
                                  if ssh_host_key is not None else provisioner.enroll(device, public_key, token))
            except (InvalidEnrollment, ValueError):
                self._send(400, {"error": "invalid_request"})
            except EnrollmentRejected:
                self._send(403, {"error": "enrollment_rejected"})
            except Exception:
                self._send(500, {"error": "enrollment_failed"})
            else:
                self._send(200, {"device": enrollment.device, "address": enrollment.address, "public_key": enrollment.public_key, "server_endpoint": wireguard_endpoint, "server_public_key": subprocess.run(["wg", "show", "gway", "public-key"], check=True, capture_output=True, text=True).stdout.strip(), "server_tunnel_ip": str(provisioner.ledger.gateway), "enrollment_url": public_url, "created": not enrollment.already_active, "repaired": repair_host_identity})
    return Handler


def serve(provisioner: Provisioner | None, *, host: str, port: int, public_url: str,
          wireguard_endpoint: str, read_only_stage: bool = False,
          deferred: DeferredPreparations | None = None) -> None:
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("Watchtower service must bind a loopback address")
    if read_only_stage:
        if provisioner is not None:
            raise ValueError("read-only stage must not receive a provisioner")
    elif provisioner is None:
        raise ValueError("active Watchtower service requires a provisioner")
    else:
        provisioner.recover()
    # Feature OFF by default. A protected 0600 root-owned key must be
    # deliberately installed before the loopback API can accept claims.
    if os.environ.get("GWAY_SD_PREPARATIONS_ENABLED") == "1":
        if read_only_stage or provisioner is None or deferred is not None:
            raise ValueError("invalid deferred enrollment activation")
        from .deferred_enrollment_cli import read_sealing_key
        from .deferred_enrollment import DeferredPreparations
        deferred = DeferredPreparations(
            provisioner.ledger.path,
            sealing_key=read_sealing_key(Path("/etc/gway-remote/sd-sealing.key")))
    httpd = ThreadingHTTPServer((host, port), make_handler(
        provisioner, public_url=public_url, wireguard_endpoint=wireguard_endpoint,
        read_only_stage=read_only_stage, deferred=deferred))
    httpd.serve_forever()
