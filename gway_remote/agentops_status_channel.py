"""Opt-in outbound HTTPS transport for explicitly allowlisted operations."""
from collections import deque
from dataclasses import dataclass
import hashlib
import hmac
from http.client import HTTPSConnection, HTTPException, RemoteDisconnected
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

from .mcp_https_read_contract import (AGENTOPS, NODE, BASE_READS, STATUS_READS, PAGE_READS,
                                     TASK_READS, TASK_CANCEL, SCHEDULED_GET, RECURRING_GET, execute_request,
                                     COMMIT_CHECKS, WORKFLOW_RUNS, BRANCH_RULES, REPO_CONTEXT_CHECKS, REPO_READS, TASK_LIST, WORKSPACE_STATUS,
                                     LEDGER_PAGES, SCHEDULED_LIST, RECURRING_LIST,
                                     DAILY_HEALTH_STATUS, WORKFLOW_LIST, REPO_PR,
                                     REPO_ISSUE, REPO_PRS, WORKFLOW_HEALTH, REVIEW_SUMMARY, OBSERVE_SUMMARY,
                                     observe_summary_evidence, repo_prs_evidence, repo_prs_provider_compatible,
                                     poll_offers, read_request)
_PRIVATE_V4 = tuple(ipaddress.IPv4Network(cidr) for cidr in
                    ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
PATH = "/internal/agentops-status/v1"
PATH_V2 = "/internal/gway-read/v2"
PATH_V3 = "/internal/gway-read/v3"
MAX_BODY_V2 = 256 * 1024
# gway-repo stdio already caps its JSON-RPC frame at 256 KiB. Preserve
# that result while allowing the longer, correlated HTTPS envelope only
# for these negotiated operations.
MAX_REPO_FRAME = MAX_BODY_V2 + 64
EXTENDED_FLAG = "GWAY_AGENTOPS_STATUS_EXTENDED_READS"
PAGE_FLAG = "GWAY_AGENTOPS_STATUS_PAGE_READS"
TASK_FLAG = "GWAY_AGENTOPS_STATUS_TASK_READS"
CANCEL_FLAG = "GWAY_AGENTOPS_STATUS_TASK_CANCEL"
SCHEDULE_FLAG = "GWAY_AGENTOPS_STATUS_SCHEDULED_GET"
RECURRING_FLAG = "GWAY_AGENTOPS_STATUS_RECURRING_GET"
TASK_LIST_FLAG = "GWAY_AGENTOPS_STATUS_TASK_LIST"
LEDGER_FLAGS = {
    SCHEDULED_LIST: "GWAY_AGENTOPS_STATUS_SCHEDULED_LIST",
    RECURRING_LIST: "GWAY_AGENTOPS_STATUS_RECURRING_LIST",
}
DAILY_HEALTH_FLAG = "GWAY_AGENTOPS_STATUS_DAILY_HEALTH"
OBSERVE_SUMMARY_FLAG = "GWAY_AGENTOPS_STATUS_OBSERVE_SUMMARY"
WORKSPACE_FLAG = "GWAY_AGENTOPS_STATUS_WORKSPACE_SESSION"
REPO_FLAGS = {
    COMMIT_CHECKS: "GWAY_REPO_HTTPS_COMMIT_CHECKS",
    WORKFLOW_RUNS: "GWAY_REPO_HTTPS_WORKFLOW_RUNS",
    BRANCH_RULES: "GWAY_REPO_HTTPS_BRANCH_RULES",
    REPO_CONTEXT_CHECKS: "GWAY_REPO_HTTPS_CONTEXT_CHECKS",
    WORKFLOW_LIST: "GWAY_REPO_HTTPS_WORKFLOW_LIST",
    REPO_PR: "GWAY_REPO_HTTPS_PR",
    REPO_ISSUE: "GWAY_REPO_HTTPS_ISSUE",
    REPO_PRS: "GWAY_REPO_HTTPS_PRS",
    WORKFLOW_HEALTH: "GWAY_REPO_HTTPS_WORKFLOW_HEALTH",
    REVIEW_SUMMARY: "GWAY_REPO_HTTPS_REVIEW_SUMMARY",
}
MAX_BODY = 64 * 1024
_ID = re.compile(r"[0-9a-f]{32}")
_LOG = logging.getLogger(__name__)


class NotDispatched(Exception):
    """Only this outcome permits the original SSH path."""


class UnsupportedWire(Exception):
    """The very first v2 poll was rejected before the worker got any work."""


@dataclass(eq=False)
class _Slot:
    request: str | None = None
    wire_version: int | None = None
    offered: frozenset | None = None
    operation: str | None = None
    arguments: dict | None = None
    result: dict | None = None
    finished: bool = False
    closed: bool = False


class StatusChannel:
    def __init__(self, *, workers=2, poll_seconds=8, call_seconds=7, extended_reads=False, page_reads=False, task_reads=False, task_cancel=False,
                 scheduled_get=False, recurring_get=False, repo_reads=frozenset(), workspace_status=False, task_list=False,
                 ledger_pages=frozenset(), daily_health=False, observe_summary=False):
        if not 1 <= workers <= 4 or not 0 < poll_seconds <= 10 or not 0 < call_seconds <= 10:
            raise ValueError("invalid channel limits")
        self.workers = workers
        self.poll_seconds = poll_seconds
        self.call_seconds = call_seconds
        self.extended_reads = extended_reads is True
        self.page_reads = page_reads is True and self.extended_reads
        self.task_reads = task_reads is True and self.page_reads
        self.task_cancel = task_cancel is True and self.task_reads
        self.scheduled_get = scheduled_get is True and self.page_reads
        self.recurring_get = recurring_get is True and self.page_reads
        self.task_list = task_list is True and self.page_reads
        self.daily_health = daily_health is True and self.page_reads
        self.observe_summary = observe_summary is True and self.page_reads
        self.ledger_pages = ledger_pages & LEDGER_PAGES if self.page_reads else frozenset()
        self.workspace_status = workspace_status is True and self.page_reads
        self.repo_reads = (repo_reads & REPO_READS) if self.page_reads else frozenset()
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

    def call(self, operation=AGENTOPS, arguments=None, *, trusted_scope="read"):
        arguments = {} if arguments is None else arguments
        request_plan = (execute_request(operation, arguments, trusted_scope=trusted_scope)
                        if operation == TASK_CANCEL else read_request(operation, arguments))
        with self._lock:
            if operation != AGENTOPS and (not self.extended_reads or
                    any(item.operation not in (None, AGENTOPS) for item in self._active)):
                raise NotDispatched()  # Preserve capacity for the existing status route.
            reads = TASK_READS if self.task_reads else PAGE_READS if self.page_reads else STATUS_READS
            if self.scheduled_get:
                reads = reads | {SCHEDULED_GET}
            if self.recurring_get:
                reads = reads | {RECURRING_GET}
            reads = reads | self.repo_reads | self.ledger_pages
            if self.daily_health:
                reads = reads | {DAILY_HEALTH_STATUS}
            if self.observe_summary:
                reads = reads | {OBSERVE_SUMMARY}
            if self.workspace_status:
                reads = reads | {WORKSPACE_STATUS}
            if self.task_list:
                reads = reads | {TASK_LIST}
            if operation not in reads and not (operation == TASK_CANCEL and self.task_cancel):
                raise NotDispatched()
            slot = next((item for item in self._idle
                         if operation == AGENTOPS or operation in (item.offered or ())), None)
            if slot is None:
                raise NotDispatched()
            from .mcp_perf_profile import transport
            transport("https")
            self._idle.remove(slot)
            from .agentops_invocation_trace import current_id, event
            request = current_id() or secrets.token_hex(16)
            slot.request = request
            slot.operation, slot.arguments = operation, request_plan["arguments"]
            started = time.monotonic()
            outcome = "uncertain"

            def trace(stage):
                try:
                    if operation == AGENTOPS:  # Preserve passive AgentOps-only metrics.
                        event(stage, request, node=NODE, tool="status", scope="read", transport="https")
                except OSError:
                    pass

            trace("transport")
            self._lock.notify_all()
            try:
                budget = self.call_seconds if operation == AGENTOPS else max(self.call_seconds, 10)
                self._lock.wait_for(lambda: slot.finished or slot.closed, timeout=budget)
                if not slot.finished:
                    raise TimeoutError("outbound read delivery uncertain")
                if slot.result is None:
                    raise RuntimeError("outbound node rejected read")
                if operation == OBSERVE_SUMMARY and not observe_summary_evidence(
                        slot.result, request_plan["arguments"], request):
                    # Keep the original error/result for the caller. It is not
                    # a successful cutover sample and must never be replayed.
                    outcome = "invalid_summary"
                elif operation == REPO_PRS and not repo_prs_evidence(slot.result, request_plan["arguments"]):
                    outcome = "invalid_result"
                else:
                    outcome = "returned"
                return slot.result
            finally:
                trace(outcome)
                # Always retain a countable outcome for the two newly enabled
                # routes, without any repository, run ID or provider content.
                if operation != AGENTOPS or os.environ.get("GWAY_MCP_ROUTE_TIMING") == "1":
                    try:
                        prefix = ("agentops_outbound_status" if operation == AGENTOPS
                                  else f"gway_outbound_execute operation={operation}" if operation == TASK_CANCEL
                                  else f"gway_outbound_read operation={operation}")
                        print(prefix + f" outcome={outcome}"
                              f" elapsed_ms={int((time.monotonic() - started) * 1000)}",
                              file=sys.stderr, flush=True)
                    except OSError:
                        pass
                if slot.finished:
                    slot.request, slot.result, slot.finished = None, None, False
                    slot.operation, slot.arguments = None, None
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
        paths = {PATH: 1, PATH_V2: 2} if self.server.channel.extended_reads else {PATH: 1}
        if self.server.channel.page_reads:
            paths[PATH_V3] = 3
        version = paths.get(self.path)
        if version is None or time.monotonic() >= self.expires:
            self.close_connection = True
            self.reply(404)
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or re.fullmatch(r"[0-9]{1,6}", lengths[0]) is None):
                raise ValueError("invalid length")
            if self.slot.wire_version not in (None, version):
                raise ValueError("changed wire version on active session")
            self.slot.wire_version = version
            size = int(lengths[0])
            limit = MAX_BODY if version == 1 else MAX_BODY_V2
            repo_result = (version == 3 and self.slot.operation in self.server.channel.repo_reads
                           and self.slot.request is not None)
            if not 1 <= size <= (MAX_REPO_FRAME if repo_result else limit):
                raise ValueError("invalid size")
            value = json.loads(self.rfile.read(size))
            poll_keys = {"poll", "offers"} if version == 3 else {"poll"}
            if type(value) is dict and set(value) == poll_keys and value["poll"] is True:
                offered = (poll_offers(value["offers"], task_reads=self.server.channel.task_reads,
                                       task_cancel=self.server.channel.task_cancel,
                                       scheduled_get=self.server.channel.scheduled_get,
                                       recurring_get=self.server.channel.recurring_get,
                                       repo_reads=self.server.channel.repo_reads,
                                       workspace_status=self.server.channel.workspace_status,
                                       task_list=self.server.channel.task_list,
                                       ledger_pages=self.server.channel.ledger_pages,
                                       daily_health=self.server.channel.daily_health,
                                       observe_summary=self.server.channel.observe_summary) if version == 3
                           else STATUS_READS if version == 2 else BASE_READS)
                if self.slot.offered is not None and self.slot.offered != offered:
                    raise ValueError("changed capabilities on active session")
                self.slot.offered = offered
                request = self.server.channel.poll(self.slot)
                if request:
                    body = {"request": request}
                    if version >= 2:
                        body.update(operation=self.slot.operation, arguments=self.slot.arguments)
                    self.reply(200, body)
                else:
                    self.reply(204)
                return
            if (type(value) is not dict or set(value) != {"request", "result"}
                    or not isinstance(value["request"], str)
                    or not _ID.fullmatch(value["request"])
                    or (value["result"] is not None and type(value["result"]) is not dict)):
                raise ValueError("invalid result")
            if repo_result and not valid_result(value["result"], limit):
                if value["result"] is not None:
                    raise ValueError("oversized repo result")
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


def wire_version(env):
    """Independent opt-in lets an older, live runtime ignore the staged flag."""
    extended, pages = env.get(EXTENDED_FLAG, "0"), env.get(PAGE_FLAG, "0")
    if extended not in ("0", "1") or pages not in ("0", "1") or (pages == "1" and extended != "1"):
        raise ValueError("invalid HTTPS read flags")
    return 3 if pages == "1" else 2 if extended == "1" else 1


def task_reads_enabled(env):
    flag = env.get(TASK_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("task reads require v3")
    return flag == "1"


def task_cancel_enabled(env):
    flag = env.get(CANCEL_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and not task_reads_enabled(env)):
        raise ValueError("task cancellation requires the v3 task transport")
    return flag == "1"


def scheduled_get_enabled(env):
    flag = env.get(SCHEDULE_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("scheduled_get requires v3")
    return flag == "1"


def recurring_get_enabled(env):
    flag = env.get(RECURRING_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("recurring_get requires v3")
    return flag == "1"


def workspace_status_enabled(env):
    flag = env.get(WORKSPACE_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("workspace session status requires v3")
    return flag == "1"


def task_list_enabled(env):
    flag = env.get(TASK_LIST_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("task list requires v3")
    return flag == "1"


def repo_reads_enabled(env):
    enabled = set()
    for operation, key in REPO_FLAGS.items():
        flag = env.get(key, "0")
        if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
            raise ValueError("repo HTTPS operation requires v3")
        if flag == "1":
            enabled.add(operation)
    return frozenset(enabled)


def observe_summary_enabled(env):
    flag = env.get(OBSERVE_SUMMARY_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("observe summary requires v3")
    return flag == "1"


def daily_health_enabled(env):
    flag = env.get(DAILY_HEALTH_FLAG, "0")
    if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
        raise ValueError("daily health requires v3")
    return flag == "1"


def ledger_pages_enabled(env):
    enabled = set()
    for operation, key in LEDGER_FLAGS.items():
        flag = env.get(key, "0")
        if flag not in ("0", "1") or (flag == "1" and wire_version(env) != 3):
            raise ValueError("AgentOps ledger pages require v3")
        if flag == "1":
            enabled.add(operation)
    return frozenset(enabled)


def valid_result(result, budget, *, ensure_ascii=True):
    return type(result) is dict and len(json.dumps(result, ensure_ascii=ensure_ascii,
        allow_nan=False, separators=(",", ":")).encode()) <= budget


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
    version = wire_version(env)
    channel = StatusChannel(extended_reads=version >= 2, page_reads=version == 3,
                            task_reads=task_reads_enabled(env), task_cancel=task_cancel_enabled(env),
                            scheduled_get=scheduled_get_enabled(env), recurring_get=recurring_get_enabled(env), repo_reads=repo_reads_enabled(env),
                            workspace_status=workspace_status_enabled(env), task_list=task_list_enabled(env),
                            ledger_pages=ledger_pages_enabled(env), daily_health=daily_health_enabled(env),
                            observe_summary=observe_summary_enabled(env))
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
    return _run_https_read(AGENTOPS, {}, request)


def _run_https_read(operation, arguments, request):
    return _run_https_provider(read_request(operation, arguments), request)


def _run_https_execute(operation, arguments, request):
    # Only the mutually authenticated, pinned channel selects this operation;
    # live node admission still enforces registration and remote policy.
    return _run_https_provider(execute_request(operation, arguments, trusted_scope="execute"), request)


def _run_https_provider(contract, request):
    from .node_exec_protocol import serve_one
    payload = {"node": NODE, "request_id": request, **contract}
    # Internal-only guard: the node checks the same registered release it will
    # dispatch, not a prior discovery snapshot or caller-supplied revision.
    options = {"trusted_relay": True}
    if contract["provider"] == "repo" and contract["tool"] == "prs":
        options["require_reviewed_repo_prs"] = True
    response = serve_one(json.dumps(payload).encode(), **options)
    if (response.get("node") != NODE or response.get("request_id") != request
            or type(response.get("result")) is not dict):
        raise ValueError("invalid outbound read reply")
    return response["result"]


def _repo_prs_available():
    from .mcp_installed_providers import discover_installed_providers
    try:
        return repo_prs_provider_compatible(discover_installed_providers())
    except (OSError, ValueError, TypeError, RuntimeError, RecursionError):
        # Only withdraw the new offer; other routes retain their own admission.
        return False


def worker_session(connection, read_status=_agentops_status, *, max_age=45, clock=time.monotonic,
                   extended_reads=False, read_extended=_run_https_read, page_reads=False, task_reads=False,
                   task_cancel=False, scheduled_get=False, recurring_get=False, repo_reads=frozenset(),
                   workspace_status=False, task_list=False, ledger_pages=frozenset(), daily_health=False, observe_summary=False,
                   execute_extended=_run_https_execute):
    """One authenticated keep-alive, with no replay of a delivered call."""
    if task_cancel and not task_reads:
        raise ValueError("task cancellation requires the v3 task transport")
    if observe_summary and not page_reads:
        raise ValueError("observe summary requires v3")
    if daily_health and not page_reads:
        raise ValueError("daily health requires v3")
    if ledger_pages and (not page_reads or ledger_pages - LEDGER_PAGES):
        raise ValueError("unsupported AgentOps HTTPS list page")
    if scheduled_get and not page_reads:
        raise ValueError("scheduled_get requires v3")
    if task_list and not page_reads:
        raise ValueError("task list requires v3")
    if workspace_status and not page_reads:
        raise ValueError("workspace session status requires v3")
    if repo_reads and (not page_reads or repo_reads - REPO_READS):
        raise ValueError("unsupported repo HTTPS operation")
    if recurring_get and not page_reads:
        raise ValueError("recurring_get requires v3")
    if task_reads and not page_reads:
        raise ValueError("task reads require v3")
    if page_reads and not extended_reads:
        raise ValueError("page reads require extended HTTPS")
    path, limit = ((PATH_V3 if page_reads else PATH_V2, MAX_BODY_V2)
                   if extended_reads else (PATH, MAX_BODY))
    offers = (TASK_READS if task_reads else PAGE_READS if page_reads else
              STATUS_READS if extended_reads else BASE_READS)
    if task_cancel:
        offers = offers | {TASK_CANCEL}
    if scheduled_get:
        offers = offers | {SCHEDULED_GET}
    if recurring_get:
        offers = offers | {RECURRING_GET}
    offers = offers | repo_reads | ledger_pages
    if daily_health:
        offers = offers | {DAILY_HEALTH_STATUS}
    if observe_summary:
        offers = offers | {OBSERVE_SUMMARY}
    if workspace_status:
        offers = offers | {WORKSPACE_STATUS}
    if task_list:
        offers = offers | {TASK_LIST}
    advertised = None
    initial_poll = True
    def exchange(value, *, ensure_ascii=True, sending_limit=limit):
        body = json.dumps(value, ensure_ascii=ensure_ascii, separators=(",", ":"), allow_nan=False).encode()
        if len(body) > sending_limit:
            raise ValueError("oversized response")
        connection.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        try:
            reply = connection.getresponse()
        except RemoteDisconnected:
            # Older listeners close an unknown path without draining its poll
            # body; TLS can turn their 404 into an EOF. There is no delivered
            # request on this worker to replay on the new v1 connection.
            if extended_reads and initial_poll:
                raise UnsupportedWire() from None
            raise
        with reply as response:
            raw = response.read(limit + 1)
            if extended_reads and initial_poll and response.status == 404:
                raise UnsupportedWire()
            if len(raw) > limit or response.status not in (200, 204):
                raise ValueError("bad channel reply")
            # http.client must not transparently continue a delivered request
            # on a different connection; leases are scoped to the TLS socket.
            if response.will_close or connection.sock is None:
                raise OSError("outbound session closed")
            return json.loads(raw) if response.status == 200 else None

    expires = clock() + max_age
    seen = set()
    while clock() < expires and len(seen) < 256:
        current = offers
        if REPO_PRS in current and not _repo_prs_available():
            current = current - {REPO_PRS}
        if advertised is not None and advertised != current:
            # Capabilities are fixed for a TLS connection. Reconnect to publish
            # a new offer set; no request is outstanding at this point.
            return
        advertised = current
        poll = {"poll": True, **({"offers": sorted(advertised)} if page_reads else {})}
        msg = exchange(poll)
        initial_poll = False
        if msg is None:
            continue
        expected = {"request", "operation", "arguments"} if extended_reads else {"request"}
        if (type(msg) is not dict or set(msg) != expected or type(msg["request"]) is not str
                or not _ID.fullmatch(msg["request"]) or msg["request"] in seen):
            raise ValueError("invalid delivery")
        request = msg["request"]
        seen.add(request)
        # AgentOps stdio already limits the entire UTF-8 JSON-RPC frame to
        # 64 KiB. Keep its encoding for these routes; ASCII-escaping non-ASCII
        # text again could inflate a valid provider result above the TLS cap.
        ascii_result = not (extended_reads and msg["operation"] in (RECURRING_GET, TASK_LIST, SCHEDULED_LIST,
                                                                  RECURRING_LIST, DAILY_HEALTH_STATUS))
        repo_result = page_reads and isinstance(msg["operation"], str) and msg["operation"] in repo_reads
        try:
            if extended_reads:
                if type(msg["operation"]) is not str or msg["operation"] not in advertised:
                    raise ValueError("operation was not offered")
                if msg["operation"] == TASK_CANCEL:
                    execute_request(msg["operation"], msg["arguments"], trusted_scope="execute")
                    result = execute_extended(msg["operation"], msg["arguments"], request)
                else:
                    read_request(msg["operation"], msg["arguments"])
                    result = read_extended(msg["operation"], msg["arguments"], request)
            else:
                result = read_status(request)
            if not valid_result(result, limit if repo_result else limit - 128, ensure_ascii=ascii_result):
                result = None
        except (RuntimeError, ValueError, OSError, TypeError, RecursionError):
            result = None
        if exchange({"request": request, "result": result}, ensure_ascii=ascii_result,
                    sending_limit=MAX_REPO_FRAME if repo_result else limit) is not None:
            raise ValueError("invalid result acknowledgment")


def worker_main(argv=None):
    from argparse import ArgumentParser
    parser = ArgumentParser(description="Serve reviewed status reads over outbound HTTPS")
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

    try:
        configured_version = wire_version(os.environ)
        task_reads = task_reads_enabled(os.environ)
        task_cancel = task_cancel_enabled(os.environ)
        scheduled_get = scheduled_get_enabled(os.environ)
        recurring_get = recurring_get_enabled(os.environ)
        repo_reads = repo_reads_enabled(os.environ)
        workspace_status = workspace_status_enabled(os.environ)
        task_list = task_list_enabled(os.environ)
        ledger_pages = ledger_pages_enabled(os.environ)
        daily_health = daily_health_enabled(os.environ)
        observe_summary = observe_summary_enabled(os.environ)
    except ValueError as exc:
        parser.error(str(exc))

    def connect():
        return HTTPSConnection(target.hostname, target.port or 443, context=context, timeout=12)

    def loop():
        delay = 0.25
        while True:
            try:
                # A downgrade is permitted only after the first unsupported
                # poll. Each try uses a new authenticated connection.
                for version in range(configured_version, 0, -1):
                    connection = connect()
                    try:
                        worker_session(connection, extended_reads=version >= 2,
                                       page_reads=version == 3, task_reads=task_reads and version == 3,
                                       task_cancel=task_cancel and version == 3,
                                       scheduled_get=scheduled_get and version == 3,
                                       recurring_get=recurring_get and version == 3,
                                       repo_reads=repo_reads if version == 3 else frozenset(),
                                       workspace_status=workspace_status and version == 3,
                                       task_list=task_list and version == 3,
                                       ledger_pages=ledger_pages if version == 3 else frozenset(),
                                       daily_health=daily_health and version == 3,
                                       observe_summary=observe_summary and version == 3)
                        break
                    except UnsupportedWire:
                        continue
                    finally:
                        connection.close()
                delay = 0.25
            except (OSError, ValueError, HTTPException):
                time.sleep(delay)
                delay = min(delay * 2, 8)

    # Started only by the explicitly opted-in node operator, with fixed capacity.
    threading.Thread(target=loop, daemon=True).start()
    loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())
