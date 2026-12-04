"""Private HTTP adapter; TLS termination belongs to the trusted gateway."""
import hmac
import json
import os
import re
from time import perf_counter_ns
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address

from . import mobile, github_health, mobile_odoo_quotations
from .agent_ops_adapter import AgentOpsError
from .mobile_device_tokens import DeviceCredentials

WIREGUARD_BIND_ADDRESS = "10.90.0.2"
MAX_BODY = 8192
MAX_RESPONSE = 1024 * 1024


def handler_for(token, device_credentials=None):
    if not isinstance(token, str) or not token:
        raise ValueError("A nonempty API token is required")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Do not log URL query parameters, authorization headers, or bodies.
            pass

        def respond(self, status, document):
            data = json.dumps(document, allow_nan=False).encode("utf-8")
            if len(data) > MAX_RESPONSE:
                status = 500
                data = b'{"error":"response_too_large"}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            supplied = self.headers.get("Authorization", "")
            if not supplied.startswith("Bearer ") or len(supplied) > 160:
                self.respond(401, {"error": "unauthorized"})
                return None
            credential = supplied[7:]
            if hmac.compare_digest(credential.encode("utf-8"), token.encode("utf-8")):
                return "execute"  # existing mobile API bearer
            scope = device_credentials.verify(credential) if device_credentials is not None else None
            if scope is None:
                self.respond(401, {"error": "unauthorized"})
            return scope

        def do_GET(self):
            match = re.fullmatch(r"/api/v1/odoo/quotations/([1-9][0-9]{0,9})/pdf", self.path)
            allowed = ("/api/v1/health", "/api/v1/commands", "/api/v1/github-health")
            if not match and self.path not in allowed:
                self.respond(404, {"error": "not_found"})
                return
            if self.authorized() is None:
                return
            if match:
                try:
                    filename, data = mobile_odoo_quotations.download(int(match.group(1)))
                    disposition = mobile_odoo_quotations.filename_headers(filename)
                except ValueError:
                    self.respond(400, {"error": "invalid_quotation_id"})
                    return
                except Exception:
                    self.respond(502, {"error": "odoo_pdf_unavailable"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", disposition)
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path == "/api/v1/health":
                self.respond(200, {"status": "ok", "api": "gway-remote/v1"})
            elif self.path == "/api/v1/github-health":
                self.respond(200, github_health.read_snapshot())
            else:
                self.respond(200, {"commands": mobile.commands()})

        def do_POST(self):
            if self.path != "/api/v1/execute":
                self.respond(404, {"error": "not_found"})
                return
            permission = self.authorized()
            if permission is None:
                return
            length = self.headers.get("Content-Length")
            if length is None or not length.isascii() or not length.isdecimal():
                self.respond(411, {"error": "content_length_required"})
                return
            if int(length) > MAX_BODY:
                self.respond(413, {"error": "request_too_large"})
                return
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                self.respond(415, {"error": "unsupported_media_type"})
                return
            try:
                request = json.loads(self.rfile.read(int(length)))
            except (UnicodeDecodeError, ValueError):
                self.respond(400, {"error": "invalid_json"})
                return
            if not isinstance(request, dict) or set(request) != {"command", "arguments"}:
                self.respond(400, {"error": "invalid_request"})
                return
            if permission == "read" and (request["command"] == "agent-history" or not any(
                spec.get("name") == request["command"] and spec.get("read_only") is True
                for spec in mobile.commands()
            )):
                self.respond(403, {"error": "read_only_credential"})
                return
            try:
                started_ns = perf_counter_ns()
                if request["command"] == "deployments-targets":
                    result = mobile.mobile_deployments.destination_view(request["arguments"], permission)
                else:
                    result = mobile.execute(request["command"], request["arguments"])
                if request["command"] == "status-quick" and isinstance(result, dict):
                    result = {**result, "mobile_access": permission}
                execution_ns = perf_counter_ns() - started_ns
            except AgentOpsError as exc:
                self.respond(409 if exc.code in ("agent_busy", "agent_duplicate") else 502,
                             {"error": exc.code})
                return
            except ValueError as exc:
                self.respond(400, {"error": str(exc)})
                return
            except Exception:
                self.respond(500, {"error": "execution_failed"})
                return
            operation_status = "completed"
            if request["command"] == "agent-issue":
                # The transport finished, NOT the Codex invocation.
                dispatch_state = (result.get("data", {}).get("state")
                                  if isinstance(result, dict) else None)
                operation_status = {
                    "requested": "requested",
                    "already_requested": "already_requested",
                    "launch_unconfirmed": "unknown",
                }.get(dispatch_state, "unknown")
            self.respond(200, {"command": request["command"], "status": operation_status,
                               "execution_ns": execution_ns, "result": result})

    return Handler


def serve(host="127.0.0.1", port=8765, token=None):
    if not (ip_address(host).is_loopback or host == WIREGUARD_BIND_ADDRESS):
        raise ValueError("API must bind to loopback or the configured WireGuard address")
    token = token if token is not None else os.environ.get("GWAY_REMOTE_API_TOKEN")
    with ThreadingHTTPServer((host, port), handler_for(token, DeviceCredentials())) as server:
        server.serve_forever()
