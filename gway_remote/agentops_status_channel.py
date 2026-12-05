"""Opt-in outbound HTTPS transport for one fixed read, never a general relay."""
from collections import deque
from dataclasses import dataclass
import hashlib
import hmac
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

NODE = "gway-001"
_PRIVATE_V4 = tuple(ipaddress.IPv4Network(cidr) for cidr in
                    ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
PATH = "/internal/agentops-status/v1"
MAX_BODY = 64 * 1024
_ID = re.compile(r"[0-9a-f]{32}")
_LOG = logging.getLogger(__name__)


class NotDispatched(Exception):
    """Only this outcome permits the original SSH path."""


@dataclass(eq=False)
class _Slot:
    request: str | None = None
    result: dict | None = None
    finished: bool = False
    closed: bool = False


class StatusChannel:
    def __init__(self, *, workers=2, poll_seconds=8, call_seconds=7):
        if not 1 <= workers <= 4 or not 0 < poll_seconds <= 10 or not 0 < call_seconds <= 10:
            raise ValueError("invalid channel limits")
        self.workers = workers
        self.poll_seconds = poll_seconds
        self.call_seconds = call_seconds
        self._lock = threading.Condition()
        self._idle = deque()
        self._active = set()

    def detach(self, slot):
        with self._lock:
            self._active.discard(slot)
            if slot in self._idle:
                self._idle.remove(slot)
            slot.closed = True
            self._lock.notify_all()

    def poll(self, slot):
        with self._lock:
            if slot not in self._active:
                if slot.closed or len(self._active) >= self.workers:
                    raise ValueError("worker capacity")
                self._active.add(slot)
            if slot.request is not None:
                raise ValueError("outstanding delivery")
            self._idle.append(slot)
            try:
                self._lock.wait_for(lambda: slot.request is not None or slot.closed,
                                    timeout=self.poll_seconds)
                return slot.request
            finally:
                if slot in self._idle:
                    self._idle.remove(slot)

    def report(self, slot, request, result):
        with self._lock:
            if slot.closed or slot.finished or slot.request != request:
                raise ValueError("uncorrelated result")
            slot.result = result
            slot.finished = True
            self._lock.notify_all()

    def call(self):
        with self._lock:
            if not self._idle:
                raise NotDispatched()
            slot = self._idle.popleft()
            from .agentops_invocation_trace import current_id, event
            request = current_id() or secrets.token_hex(16)
            slot.request = request
            started = time.monotonic()
            outcome = "uncertain"

            def trace(stage):
                try:
                    event(stage, request, node=NODE, tool="status", scope="read", transport="https")
                except OSError:
                    pass

            trace("transport")
            self._lock.notify_all()
            try:
                self._lock.wait_for(lambda: slot.finished or slot.closed, timeout=self.call_seconds)
                if not slot.finished:
                    raise TimeoutError("outbound status delivery uncertain")
                if slot.result is None:
                    raise RuntimeError("outbound node rejected status")
                outcome = "returned"
                return slot.result
            finally:
                trace(outcome)
                if os.environ.get("GWAY_MCP_ROUTE_TIMING") == "1":
                    try:
                        print("agentops_outbound_status"
                              f" outcome={outcome} elapsed_ms={int((time.monotonic() - started) * 1000)}",
                              file=sys.stderr, flush=True)
                    except OSError:
                        pass
                if slot.finished:
                    slot.request, slot.result, slot.finished = None, None, False
                    self._lock.notify_all()
                else:
                    self.detach(slot)

    def wait_consumed(self, slot):
        with self._lock:
            self._lock.wait_for(lambda: slot.request is None or slot.closed,
                                timeout=self.call_seconds)
            return not slot.closed and slot.request is None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.slot = _Slot()
        self.expires = time.monotonic() + 60

    def finish(self):
        self.server.channel.detach(self.slot)
        super().finish()

    def log_message(self, *args):
        # No status contents, peer certificate material, or request IDs in logs.
        pass

    def reply(self, status, value=None):
        body = b"" if value is None else json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_POST(self):
        if self.path != PATH or time.monotonic() >= self.expires:
            self.close_connection = True
            self.reply(404)
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or re.fullmatch(r"[0-9]{1,6}", lengths[0]) is None):
                raise ValueError("invalid length")
            size = int(lengths[0])
            if not 1 <= size <= MAX_BODY:
                raise ValueError("invalid size")
            value = json.loads(self.rfile.read(size))
            if value == {"poll": True} and value["poll"] is True:
                request = self.server.channel.poll(self.slot)
                if request:
                    self.reply(200, {"request": request})
                else:
                    self.reply(204)
                return
            if (type(value) is not dict or set(value) != {"request", "result"}
                    or not isinstance(value["request"], str)
                    or not _ID.fullmatch(value["request"])
                    or (value["result"] is not None and type(value["result"]) is not dict)):
                raise ValueError("invalid result")
            self.server.channel.report(self.slot, value["request"], value["result"])
            if not self.server.channel.wait_consumed(self.slot):
                self.close_connection = True
                self.reply(409)
                return
            self.reply(204)
        except (ValueError, TypeError, RecursionError):
            self.close_connection = True
            self.reply(400)


class _TLSServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address, channel, context, client_pin, expected_peer=None):
        if not re.fullmatch(r"[0-9a-f]{64}", client_pin):
            raise ValueError("client leaf SHA-256 pin required")
        self.channel = channel
        self.context = context
        self.client_pin = client_pin
        self.expected_peer = expected_peer
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, _Handler)

    def verify_request(self, request, address):
        return self.expected_peer is None or address[0] == self.expected_peer

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            request.settimeout(3)
            with self.context.wrap_socket(request, server_side=True) as peer:
                digest = hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest()
                if not hmac.compare_digest(digest, self.client_pin):
                    return
                peer.settimeout(12)
                self.finish_request(peer, address)
        except (OSError, ValueError):
            pass
        finally:
            self.shutdown_request(request)
            self.slots.release()

    def handle_error(self, request, address):
        _LOG.warning("agentops_status_channel_connection_error")


def make_listener(address, channel, *, cert, key, client_ca, client_pin, expected_peer=None):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(cert, key)
    context.load_verify_locations(cafile=client_ca)
    return _TLSServer(address, channel, context, client_pin, expected_peer)


def _ip_json(*args):
    return json.loads(subprocess.check_output(
        ["/usr/sbin/ip", "-j", *args], stderr=subprocess.DEVNULL, timeout=3))


def private_wireguard_pair(local, peer, *, inspect=_ip_json):
    """Fail closed unless both endpoints use the existing private gway interface."""
    local, peer = ipaddress.IPv4Address(local), ipaddress.IPv4Address(peer)
    if local == peer or not all(any(ip in net for net in _PRIVATE_V4) for ip in (local, peer)):
        raise ValueError("private distinct WireGuard addresses required")
    link, = inspect("-details", "link", "show", "dev", "gway")
    if (link.get("linkinfo", {}).get("info_kind") != "wireguard"
            or "UP" not in link.get("flags", [])):
        raise ValueError("active WireGuard link required")
    local_addresses = [entry["local"] for interface in inspect("-4", "addr", "show", "dev", "gway")
                       for entry in interface.get("addr_info", []) if entry.get("family") == "inet"]
    route, = inspect("-4", "route", "get", str(peer))
    if (str(local) not in local_addresses or route.get("dev") != "gway"
            or route.get("prefsrc") != str(local)):
        raise ValueError("expected private local and peer route")
    return str(peer)


def start_listener(federation, env=os.environ):
    switch = env.get("GWAY_AGENTOPS_STATUS_CHANNEL", "0")
    if switch == "0":
        return None
    if switch != "1" or federation is None or not federation.canonical or NODE not in federation.nodes():
        raise ValueError("outbound status requires canonical enrollment")
    from .mcp_principal_admission import owner_bound
    if owner_bound("agentops"):
        raise ValueError("outbound status does not support principal-bound AgentOps")
    bind = env.get("GWAY_AGENTOPS_STATUS_BIND", "127.0.0.1:19443")
    host, port = bind.rsplit(":", 1)
    address = ipaddress.IPv4Address(host)
    if address.is_unspecified or address.is_multicast or not 1024 <= int(port) <= 65535:
        raise ValueError("explicit unprivileged listener address required")
    expected_peer = None
    if not address.is_loopback:
        expected_peer = private_wireguard_pair(host, env.get("GWAY_AGENTOPS_STATUS_NODE_PEER", ""))
    channel = StatusChannel()
    listener = make_listener(
        (str(address), int(port)), channel,
        cert=env["GWAY_AGENTOPS_STATUS_SERVER_CERT"], key=env["GWAY_AGENTOPS_STATUS_SERVER_KEY"],
        client_ca=env["GWAY_AGENTOPS_STATUS_CLIENT_CA"], client_pin=env["GWAY_AGENTOPS_STATUS_CLIENT_PIN"],
        expected_peer=expected_peer,
    )
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    try:
        thread.start()
    except BaseException:
        listener.server_close()
        raise
    federation.agentops_status_channel = channel
    return listener, thread


def _agentops_status(request):
    from .node_exec_protocol import serve_one
    payload = {"node": NODE, "request_id": request, "operation": "provider_read",
               "provider": "agentops", "tool": "status", "arguments": {}}
    response = serve_one(json.dumps(payload).encode(), trusted_relay=True)
    if (response.get("node") != NODE or response.get("request_id") != request
            or type(response.get("result")) is not dict):
        raise ValueError("invalid AgentOps status reply")
    return response["result"]


def worker_session(connection, read_status=_agentops_status, *, max_age=45, clock=time.monotonic):
    """One authenticated keep-alive, with no replay of a delivered read."""
    def exchange(value):
        body = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
        if len(body) > MAX_BODY:
            raise ValueError("oversized response")
        connection.request("POST", PATH, body=body, headers={"Content-Type": "application/json"})
        with connection.getresponse() as response:
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY or response.status not in (200, 204):
                raise ValueError("bad channel reply")
            # http.client must not transparently continue a delivered request
            # on a different connection; leases are scoped to the TLS socket.
            if response.will_close or connection.sock is None:
                raise OSError("outbound session closed")
            return json.loads(raw) if response.status == 200 else None

    expires = clock() + max_age
    seen = set()
    while clock() < expires and len(seen) < 256:
        msg = exchange({"poll": True})
        if msg is None:
            continue
        if (type(msg) is not dict or set(msg) != {"request"} or type(msg["request"]) is not str
                or not _ID.fullmatch(msg["request"]) or msg["request"] in seen):
            raise ValueError("invalid delivery")
        request = msg["request"]
        seen.add(request)
        try:
            result = read_status(request)
            if type(result) is not dict or len(json.dumps(result, ensure_ascii=True,
                    allow_nan=False, separators=(",", ":")).encode()) > MAX_BODY - 128:
                result = None
        except (RuntimeError, ValueError, OSError, TypeError, RecursionError):
            result = None
        if exchange({"request": request, "result": result}) is not None:
            raise ValueError("invalid result acknowledgment")


def worker_main(argv=None):
    from argparse import ArgumentParser
    parser = ArgumentParser(description="Serve the fixed AgentOps status read over outbound HTTPS")
    parser.add_argument("--origin", required=True)
    parser.add_argument("--server-ca", required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--local-wireguard-address",
                        help="Require the private gway route to the configured IPv4 origin")
    parser.add_argument("--probe", action="store_true",
                        help="Verify TCP and TLS only, never request a status read")
    args = parser.parse_args(argv)
    target = urlsplit(args.origin)
    if (target.scheme != "https" or not target.hostname or target.username is not None
            or target.password is not None or target.path not in ("", "/")
            or target.query or target.fragment or socket.gethostname() != NODE):
        parser.error("a fixed HTTPS origin and the canonical 001 hostname are required")
    from .node_exec_identity import require_account
    require_account()
    if args.local_wireguard_address:
        private_wireguard_pair(args.local_wireguard_address, target.hostname)
    context = ssl.create_default_context(cafile=args.server_ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(args.cert, args.key)
    if args.probe:
        from contextlib import closing
        with closing(HTTPSConnection(target.hostname, target.port or 443, context=context, timeout=5)) as probe:
            # Verify the server name and certificate with TLS. This is not
            # proof of an authenticated application poll or successful read.
            probe.connect()
        print("agentops_status_tls=reachable")
        return 0

    def loop():
        delay = 0.25
        while True:
            connection = HTTPSConnection(target.hostname, target.port or 443, context=context, timeout=12)
            try:
                worker_session(connection)
                delay = 0.25
            except (OSError, ValueError, HTTPException):
                time.sleep(delay)
                delay = min(delay * 2, 8)
            finally:
                connection.close()

    # Started only by the explicitly opted-in node operator, with fixed capacity.
    threading.Thread(target=loop, daemon=True).start()
    loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())
