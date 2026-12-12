"""Dedicated mutually authenticated TLS mail listener."""
import hashlib
import json
import ssl
from http.server import BaseHTTPRequestHandler, HTTPServer

from .mail_service import MailDenied


def server(address, service, certificates, *, certfile, keyfile, cafile):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def principal(self):
            peer = self.connection.getpeercert(binary_form=True)
            identity = certificates.get(hashlib.sha256(peer).hexdigest()) if peer else None
            if identity is None:
                raise MailDenied("Client not registered")
            return identity

        def reply(self, code, value):
            data = json.dumps(value, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                principal = self.principal()
                if self.path != "/v1/mail":
                    return self.reply(404, {"error": "not_found"})
                if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
                    raise MailDenied("Invalid request")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 400000:
                    raise MailDenied("Invalid size")
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise MailDenied("Incomplete request")
                result = service.submit(principal, json.loads(raw))
            except (MailDenied, ValueError, UnicodeError):
                return self.reply(403, {"error": "denied"})
            except Exception:
                return self.reply(503, {"error": "unavailable"})
            self.reply(200, result)

        def do_GET(self):
            try:
                principal = self.principal()
                prefix = "/v1/mail/"
                if not self.path.startswith(prefix):
                    return self.reply(404, {"error": "not_found"})
                result = service.receipt(principal, self.path[len(prefix):])
            except MailDenied:
                return self.reply(403, {"error": "denied"})
            except Exception:
                return self.reply(503, {"error": "unavailable"})
            self.reply(200, result)

    class QuietServer(HTTPServer):
        def get_request(self):
            sock, addr = super().get_request()
            sock.settimeout(15)
            try:
                return context.wrap_socket(sock, server_side=True), addr
            except BaseException:
                sock.close()
                raise

        def handle_error(self, *_args):
            pass

    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=cafile)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(certfile, keyfile)
    return QuietServer(address, Handler)
