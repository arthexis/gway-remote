#!/bin/sh
# Fixed owner diagnostic via the reviewed gway-001 Actions transport.
set -eu
unit=gway-mcp-gateway.service
dropin=/run/systemd/system/$unit.d/96-routing-benchmark.conf
mode=${1:-}
sha=${2:-}
run=${3:-}
case "$run" in *[!0-9]*|'') exit 2 ;; esac
[ "${#run}" -le 20 ] || exit 2
cleanup=gway-mcp-routing-benchmark-$run
marker="# gway-routing-benchmark:$run"
# Owner-only diagnostic launched on 001 by the existing reviewed workflow.
if [ "$mode" = https_pilot_local ] || [ "$mode" = outbound_canary_local ]; then
  [ "$#" -eq 3 ] && [ "$(id -un)" = arthe ] && [ "$(hostname -s)" = gway-001 ] || exit 2
  [ "$(readlink /opt/gway-mcp/current)" = "releases/$sha" ] || exit 3
  exec python3 -I -B - "$sha" "$mode" <<'PY_HTTPS_PILOT'
import base64
from contextlib import redirect_stderr
import http.server
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import textwrap
import time

sha = sys.argv[1]
sys.path.insert(0, str(Path("/opt/gway-mcp/releases") / sha))
from gway_remote.mcp_installed_providers import discover_installed_providers
from gway_remote.mcp_node_providers import provider_call

def ip_json(*args):
    return json.loads(subprocess.check_output(["ip", "-j", *args], timeout=3))

def private_v4(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in ipaddress.ip_network(cidr)
               for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("expected RFC1918 address")
    return str(address)

def private_endpoints():
    links = ip_json("-details", "link", "show", "dev", "gway")
    if len(links) != 1 or "UP" not in links[0]["flags"] or links[0]["linkinfo"]["info_kind"] != "wireguard":
        raise ValueError("WireGuard interface is not active")
    ip, = [private_v4(e["local"]) for row in ip_json("-4", "addr", "show", "dev", "gway")
           for e in row["addr_info"] if e["family"] == "inet"]
    route, = ip_json("-4", "route", "show", "dev", "gway")
    network = ipaddress.IPv4Network(route["dst"])
    if network.prefixlen != 32:
        raise ValueError("expected pinned WireGuard peer route")
    peer = private_v4(str(network.network_address))
    if ip == peer:
        raise ValueError("invalid WireGuard peer")
    return ip, peer

def create_certificates(path, ip):
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=path, check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "1", "-subj", "/CN=GWay HTTPS read pilot",
            "-keyout", "ca.key", "-out", "ca.pem")
    for role, extension in (("server", f"extendedKeyUsage=serverAuth\nsubjectAltName=IP:{ip}\n"),
                            ("client", "extendedKeyUsage=clientAuth\n")):
        openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-nodes", "-subj", "/CN=GWay pilot " + role, "-keyout", role + ".key", "-out", role + ".csr")
        (path / "extension").write_text(extension)
        openssl("x509", "-req", "-in", role + ".csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "1", "-extfile", "extension", "-out", role + ".pem")

class PilotServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def verify_request(self, request, address):
        return address[0] == self.peer

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, socket, address):
        try:
            socket.settimeout(12)
            with self.tls.wrap_socket(socket, server_side=True) as secured:
                self.finish_request(secured, address)
        except (OSError, ValueError):
            pass
        finally:
            socket.close()
            self.slots.release()

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *args):
        pass

    def do_GET(self):
        if (self.path != "/agentops/status" or self.headers.get("Content-Length") not in (None, "0")
                or self.headers.get("Transfer-Encoding") is not None):
            self.send_error(404)
            return
        with self.server.guard:
            if self.server.remaining <= 0:
                self.send_error(429)
                return
            self.server.remaining -= 1
        t = time.monotonic_ns()
        try:
            value = provider_call(discover_installed_providers(), provider="agentops", tool="status",
                                  arguments={}, authorized_scope="read")
            limit = json.dumps(value, separators=(",", ":")).encode()
            if len(limit) > 16384 or value.get("isError", False):
                raise ValueError("invalid result")
        except (OSError, RuntimeError, ValueError):
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(limit)))
        self.send_header("X-Pilot-Provider-Ms", str(round((time.monotonic_ns() - t) / 1e6)))
        self.end_headers()
        self.wfile.write(limit)

REMOTE = r"""
import base64
import concurrent.futures as futures
import contextlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import ssl
import stat
import statistics
import subprocess
import sys
import tempfile
import time

stage = "runtime"
sha = sys.argv[1]
ip, port = destination
release = Path("/opt/gway-mcp/releases") / sha
if Path("/opt/gway-mcp/current").resolve(strict=True) != release:
    raise SystemExit("Watchtower revision moved")
address = ipaddress.IPv4Address(ip)
if not any(address in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
    raise SystemExit("HTTPS destination is not private")
stage = "private_route"
route, = json.loads(subprocess.check_output(["/usr/sbin/ip", "-j", "route", "get", ip], timeout=3))
if route.get("dev") != "gway":
    raise SystemExit("Watchtower has no matching private WireGuard route")

sys.path.insert(0, str(release))
from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.watchtower_exec_service import CONFIG, CheckedNodeTransport
from gway_remote.watchtower_exec_transport import MultiNodeTransport
NODE = "gway-001"
stage = "pinned_ssh"
info = CONFIG.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 4096:
    raise SystemExit("Untrusted pinned node configuration")
cfg = json.loads(CONFIG.read_text())
fields = {"node", "address", "ssh_host_alias", "known_hosts",
          "identity_file", "host_key_sha256", "remote_user"}
entries = cfg.get("nodes", [{k: cfg.get(k) for k in fields}])
entry, = [r for r in entries if type(r) is dict and set(r) == fields and r["node"] == r["ssh_host_alias"] == NODE]
if cfg.get("enabled") is not True:
    raise SystemExit("Pinned SSH transport disabled")
for flag in ("GWAY_MCP_READ_SSH_MUX_001", "GWAY_MCP_WARM_STATUS_001", "GWAY_MCP_WARM_NAVIGATION_001"):
    os.environ.pop(flag, None)
adapter = ProviderTransport(MultiNodeTransport({NODE: CheckedNodeTransport(entry)}))
request = {"operation": "provider_read", "provider": "agentops", "tool": "status", "arguments": {}}

def status(reply):
    if reply.get("isError", False) or type(json.loads(reply["content"][0]["text"]).get("active")) is not bool:
        raise ValueError("not a successful status reply")

def elapsed(t):
    return (time.monotonic_ns() - t) / 1e6

def measurement(kind, context):
    if kind == "ssh_fresh":
        t = time.monotonic_ns()
        status(adapter.invoke(NODE, request, trusted_scope="read"))
        return elapsed(t), None
    conn = http.client.HTTPSConnection(ip, int(port), timeout=10, context=context)
    try:
        original = None
        if kind == "https_warm":
            conn.connect()
            original = conn.sock
            if original is None:
                raise ValueError("missing established TLS socket")
        t = time.monotonic_ns()
        conn.request("GET", "/agentops/status")
        response = conn.getresponse()
        payload = response.read(16385)
        if response.status != 200 or len(payload) > 16384:
            raise ValueError("invalid bounded HTTPS reply")
        status(json.loads(payload))
        if original is not None and conn.sock is not original:
            raise ValueError("TLS socket was not reused")
        provider_ms = int(response.getheader("X-Pilot-Provider-Ms"))
        return elapsed(t), provider_ms
    finally:
        conn.close()

def summary(values):
    x = sorted(values)
    return {"n": len(x), "p50_ms": round(statistics.median(x)),
            "p95_ms": round(x[math.ceil(.95*len(x))-1])}

stage = "client_certificates"
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix="gway-pilot-client-") as directory:
    path = Path(directory)
    for name in ("ca.pem", "client.pem", "client.key"):
        (path / name).write_bytes(base64.b64decode(bundle[name], validate=True))
    stage = "private_tls_probe"
    anon = ssl.create_default_context(cafile=str(path / "ca.pem"))
    with contextlib.closing(http.client.HTTPSConnection(ip, int(port), timeout=5, context=anon)) as conn:
        try:
            conn.request("GET", "/agentops/status")
            conn.getresponse()
        except (ssl.SSLError, ConnectionResetError, BrokenPipeError):
            pass
        else:
            raise SystemExit("Uncredentialed HTTPS unexpectedly answered")
    context = ssl.create_default_context(cafile=str(path / "ca.pem"))
    context.load_cert_chain(path / "client.pem", path / "client.key")
    stage = "benchmark"
    report = {"anonymous_denied": True, "same_pinned_ip": entry["address"] == ip, "loads": {}}
    kinds = ("ssh_fresh", "https_cold", "https_warm")
    for concurrency, repetitions in ((1, 5), (4, 2), (8, 2)):
        samples = {key: [] for key in kinds}
        for j in range(repetitions):
            for kind in (kinds if j % 2 == 0 else kinds[::-1]):
                with futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                    jobs = [pool.submit(measurement, kind, context) for _ in range(concurrency)]
                    for job in jobs:
                        try:
                            samples[kind].append(job.result())
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError):
                            samples[kind].append(None)
        row = {}
        for kind, values in samples.items():
            good = [x for x in values if x is not None]
            row[kind] = {"attempted": len(values), "failed": len(values) - len(good),
                         **(summary([x[0] for x in good]) if good else {})}
            if kind != "ssh_fresh" and good:
                row[kind]["provider"] = summary([x[1] for x in good])
        report["loads"][str(concurrency)] = row
    print("watchtower_https_pilot=" + json.dumps(report, separators=(",", ":")))
"""

OUTBOUND = r"""
import hashlib
import signal
import threading
from gway_remote import agentops_status_channel as channel

def expire(signum, frame):
    raise TimeoutError("canary window expired")

signal.signal(signal.SIGALRM, expire)
signal.alarm(128)
stage = "private_bind"
bind = route.get("prefsrc")
if bind != bind_ip:
    raise ValueError("operator path is not the expected reverse peer")
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix="gway-outbound-canary-") as directory:
    path = Path(directory)
    for name in ("ca.pem", "server.pem", "server.key"):
        (path / name).write_bytes(base64.b64decode(bundle[name], validate=True))
    broker = channel.StatusChannel()
    with channel.make_listener((bind, 0), broker, cert=path / "server.pem",
                               key=path / "server.key", client_ca=path / "ca.pem",
                               client_pin=client_pin) as listener:
        listener.verify_request = lambda sock, address: address[0] == ip
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            print("outbound_canary_port=" + str(listener.server_port), flush=True)
            stage = "verified_worker"
            until = time.monotonic() + 9
            while time.monotonic() < until:
                with broker._lock:
                    if len(broker._idle) == broker.workers:
                        break
                time.sleep(0.04)
            else:
                raise TimeoutError("worker did not reach authorized listener")

            def measure(kind):
                started = time.monotonic_ns()
                path = "ssh"
                try:
                    if kind == "candidate":
                        try:
                            path = "https"
                            value = broker.call()
                        except channel.NotDispatched:
                            path = "ssh_fallback"
                            value = adapter.invoke(NODE, request, trusted_scope="read")
                    else:
                        value = adapter.invoke(NODE, request, trusted_scope="read")
                    status(value)
                    return path, elapsed(started)
                except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, TypeError, KeyError):
                    return path, None

            stage = "compare"
            report = {"mTLS_workers": broker.workers, "loads": {}}
            kinds = ("baseline", "candidate")
            for count, repeats in ((1, 5), (4, 2), (8, 2)):
                rows = {key: [] for key in kinds}
                for i in range(repeats):
                    for kind in (kinds if i % 2 == 0 else kinds[::-1]):
                        with futures.ThreadPoolExecutor(max_workers=count) as pool:
                            rows[kind].extend(pool.map(measure, [kind] * count))
                result = {}
                for name, rows_for_name in rows.items():
                    paths = ("ssh",) if name == "baseline" else ("https", "ssh_fallback")
                    for selected in ("all", *paths):
                        attempted = [ms for where, ms in rows_for_name if selected in ("all", where)]
                        branch = [x for x in attempted if x is not None]
                        result[name + "_" + selected] = {
                            "attempted": len(attempted), "failed": len(attempted) - len(branch),
                            **(summary(branch) if branch else {})}
                report["loads"][str(count)] = result
            print("outbound_canary_report=" + json.dumps(report, separators=(",", ":")), flush=True)
        finally:
            listener.shutdown()
            thread.join(timeout=2)
signal.alarm(0)
"""


def outbound_canary(path, ip, peer):
    import concurrent.futures as futures
    import contextlib
    import hashlib
    import http.client
    import re
    import selectors

    from gway_remote.agentops_status_channel import worker_session

    client_pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert((path / "client.pem").read_text())).hexdigest()
    bundle = {name: base64.b64encode((path / name).read_bytes()).decode()
              for name in ("ca.pem", "server.pem", "server.key")}
    # Preserve the existing owner-reviewed SSH interpreter contract and use
    # only its encrypted stdin; no key material appears in command args/logs.
    preamble = f"bundle = {bundle!r}\ndestination = {(ip, 0)!r}\nbind_ip = {peer!r}\nclient_pin = {client_pin!r}\n"
    adapter_code = REMOTE.split('stage = "client_certificates"', 1)[0].strip()
    program = (preamble + "try:\n" + textwrap.indent(adapter_code + "\n" + OUTBOUND.strip(), "    ")
               + "\nexcept Exception as exc:\n"
                 "    print('outbound_canary_stage=' + stage + ':' + type(exc).__name__, flush=True)\n"
                 "    raise SystemExit(3) from None\n")
    remote = f"sudo -n -u gway-mcp-gateway -g gway-mcp-read /usr/bin/python3 -I -B - {sha}"
    proc = subprocess.Popen(["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                             "-o", "ConnectTimeout=8", "gelectriic.com", remote],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    stage = "owner_control"
    stopped = threading.Event()

    def read_line(timeout):
        end = time.monotonic() + timeout
        line = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while len(line) < 8192:
                if not selector.select(max(0, end - time.monotonic())):
                    raise TimeoutError(stage)
                c = os.read(proc.stdout.fileno(), 1)
                if not c or c == b"\n":
                    return line.decode("ascii")
                line.extend(c)
        raise ValueError("oversized diagnostic reply")

    def check_stage(row):
        if re.fullmatch(r"outbound_canary_stage=(runtime|private_route|pinned_ssh|private_bind|verified_worker|compare):[A-Za-z]{1,50}", row):
            raise SystemExit("Canary stopped: " + row)

    try:
        proc.stdin.write(program.encode())
        proc.stdin.close()
        row = read_line(14)
        check_stage(row)
        port_match = re.fullmatch(r"outbound_canary_port=([0-9]{4,5})", row)
        if not port_match or not 1024 <= int(port_match[1]) <= 65535:
            raise ValueError("listener not ready")
        port = int(port_match[1])
        stage = "private_tls"
        client = ssl.create_default_context(cafile=path / "ca.pem")
        client.load_cert_chain(path / "client.pem", path / "client.key")
        # Positively establish reachability with certificate validation before
        # collecting samples. This opens a socket but sends no tool request.
        with contextlib.closing(http.client.HTTPSConnection(peer, port, context=client, timeout=4)) as probe:
            probe.connect()
        stage = "workers"
        def run_worker():
            while not stopped.is_set():
                with contextlib.closing(http.client.HTTPSConnection(peer, port, context=client, timeout=10)) as conn:
                    try:
                        worker_session(conn)
                    except (OSError, ValueError, http.client.HTTPException):
                        stopped.wait(0.2)
        workers = [threading.Thread(target=run_worker, daemon=True) for _ in range(2)]
        for worker in workers:
            worker.start()
        row = read_line(112)
        check_stage(row)
        marker = "outbound_canary_report="
        if not row.startswith(marker) or proc.wait(timeout=5) != 0:
            raise ValueError("no completed canary report")
        value = json.loads(row[len(marker):])
        if (set(value) != {"mTLS_workers", "loads"} or value["mTLS_workers"] != 2
                or set(value["loads"]) != {"1", "4", "8"}):
            raise ValueError("outbound report contract")
        for group in value["loads"].values():
            if set(group) != {"baseline_all", "baseline_ssh", "candidate_all",
                              "candidate_https", "candidate_ssh_fallback"}:
                raise ValueError("outbound report records")
            for sample in group.values():
                if (not {"attempted", "failed"} <= set(sample) <=
                        {"attempted", "failed", "n", "p50_ms", "p95_ms"}
                        or any(type(v) is not int or not 0 <= v <= 120000 for v in sample.values())):
                    raise ValueError("outbound report values")
        print(marker + json.dumps(value, separators=(",", ":")))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit("Canary stopped: " + stage + ":" + type(exc).__name__) from None
    finally:
        stopped.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        proc.stdout.close()


try:
    ip, peer = private_endpoints()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="gway-pilot-server-") as directory:
        path = Path(directory)
        if sys.argv[2] == "outbound_canary_local":
            create_certificates(path, peer)
            outbound_canary(path, ip, peer)
            raise SystemExit(0)
        create_certificates(path, ip)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path / "server.pem", path / "server.key")
        context.load_verify_locations(path / "ca.pem")
        context.verify_mode = ssl.CERT_REQUIRED
        with PilotServer((ip, 0), Handler) as server:
            server.peer, server.tls = peer, context
            server.slots = threading.BoundedSemaphore(8)
            server.guard = threading.Lock()
            server.remaining = 58
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                bundle = {name: base64.b64encode((path / name).read_bytes()).decode()
                          for name in ("ca.pem", "client.pem", "client.key")}
                # Credentials are short-lived, pilot-only, and travel solely in
                # the encrypted stdin of the existing operator control path.
                program = ("bundle = " + repr(bundle) + "\ndestination = " +
                           repr((ip, server.server_port)) + "\ntry:\n" +
                           textwrap.indent(REMOTE.strip(), "    ") +
                           "\nexcept Exception as exc:\n"
                           "    print('https_pilot_stage=' + stage + ':' + type(exc).__name__, file=sys.stderr)\n"
                           "    raise SystemExit(3) from None\n")
                # Same exact interpreter/argument contract as the existing
                # Watchtower benchmark. Pass transport data on stdin only.
                remote = ("sudo -n -u gway-mcp-gateway -g gway-mcp-read "
                          f"/usr/bin/python3 -I -B - {sha}")
                result = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes",
                                         "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
                                         "gelectriic.com", remote], input=program,
                                        text=True, capture_output=True, timeout=145)
                safe_status = [row for row in result.stdout.splitlines()
                               if row.startswith("watchtower_https_pilot=")]
                if result.returncode or len(safe_status) != 1:
                    # Do not print arbitrary stderr or generated key material.
                    message = result.stderr.strip().splitlines()[-1:] or [""]
                    safe = {"Watchtower has no matching private WireGuard route",
                            "Watchtower revision moved", "Uncredentialed HTTPS unexpectedly answered",
                            "Untrusted pinned node configuration", "Pinned SSH transport disabled"}
                    if result.returncode == 255:
                        reason = "existing operator control connection failed"
                    elif message[0] in safe:
                        reason = message[0]
                    elif __import__("re").fullmatch(
                            r"https_pilot_stage=(runtime|private_route|pinned_ssh|client_certificates|private_tls_probe|benchmark):[A-Za-z]{1,50}", message[0]):
                        reason = message[0]
                    elif result.stderr.startswith("sudo:"):
                        reason = "operator preflight refused the diagnostic interpreter"
                    else:
                        reason = "private path or client preflight failed"
                    raise SystemExit("HTTPS pilot stopped: " + reason)
                print(safe_status[0])
            finally:
                server.shutdown()
                worker.join(timeout=3)
except (OSError, ValueError, subprocess.SubprocessError, KeyError) as e:
    raise SystemExit("HTTPS pilot unavailable: " + type(e).__name__) from None
PY_HTTPS_PILOT
fi

case "$mode" in start|start_reuse|start_warm|start_navigation|report|stop|ssh_compare|status_concurrency) ;; *) exit 2 ;; esac
case "$sha" in *[!0-9a-f]*|'') exit 2 ;; esac
[ "${#sha}" -eq 40 ] && [ "$(id -un)" = ubuntu ] || exit 2
if [ "$mode" = report ]; then
  [ "$#" -eq 4 ] || exit 2
elif [ "$mode" != status_concurrency ]; then
  [ "$#" -eq 3 ] || exit 2
else
  [ "$#" -eq 5 ] || exit 2
fi

health() {
  systemctl is-active --quiet "$unit"
  python3 -c '
from urllib.error import HTTPError
from urllib.request import urlopen
try:
    urlopen("http://127.0.0.1:19010/mcp", timeout=4).close()
except HTTPError as exc:
    if exc.code == 405:
        raise SystemExit(0)
raise SystemExit("Watchtower gateway loopback health check failed")
'
}

wait_health() {
  i=0
  until health; do
    i=$((i+1)); [ "$i" -lt 5 ] || return 4
    sleep 1
  done
}

if [ "$mode" = stop ]; then
  # Fixed filename belongs only to this diagnostic; no other units are touched.
  if [ -f "$dropin" ]; then
    [ ! -L "$dropin" ] && grep -Fxq "$marker" "$dropin" || exit 3
    sudo -n systemctl start "$cleanup.service"
    if systemctl is-active --quiet "$cleanup.timer"; then
      sudo -n systemctl stop "$cleanup.timer"
    fi
  fi
  [ ! -e "$dropin" ] && [ ! -L "$dropin" ]
  wait_health
  printf 'watchtower_routing_timers=restored\n'
  exit 0
fi

# The passive report reads a versioned journal schema across service revisions.
# All active diagnostics still require the exact installed revision.
if [ "$mode" != status_concurrency ]; then
  [ "$(readlink /opt/gway-mcp/current)" = "releases/$sha" ] || exit 3
fi


if [ "$mode" = ssh_compare ]; then
  health
  # Execute only fixed reads as the gateway service user, without changing it.
  sudo -n -u gway-mcp-gateway -g gway-mcp-read /usr/bin/python3 -I -B - "$sha" <<'PY'
import json
from contextlib import redirect_stderr
import os
from pathlib import Path
import re
import selectors
import stat
import statistics
import subprocess
import sys
import time

sha = sys.argv[1]
if not re.fullmatch("[a-f0-9]{40}", sha):
    raise SystemExit("Invalid installed revision")
release = Path("/opt/gway-mcp/releases") / sha
if Path("/opt/gway-mcp/current").resolve(strict=True) != release:
    raise SystemExit("Installed revision moved")
sys.path.insert(0, str(release))
from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.android_path_timing import paired_status_phases
from gway_remote.mcp_read_ssh_mux import read_request_scope, _SCOPE
from gway_remote.watchtower_exec_service import CONFIG, CheckedNodeTransport
from gway_remote.watchtower_exec_transport import MultiNodeTransport, SSHTransport
import gway_remote.watchtower_exec_service as transport_service

NODE = "gway-001"
fields = {"node", "address", "ssh_host_alias", "known_hosts",
          "identity_file", "host_key_sha256", "remote_user"}
info = CONFIG.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 4096:
    raise SystemExit("Untrusted pinned node configuration")
config = json.loads(CONFIG.read_text())
if config.get("enabled") is not True:
    raise SystemExit("Pinned transport disabled")
entries = config.get("nodes", [{k: config.get(k) for k in fields}])
candidates = [r for r in entries if isinstance(r, dict) and set(r) == fields
              and r["node"] == NODE and r["ssh_host_alias"] == NODE]
if len(candidates) != 1:
    raise SystemExit("Expected one pinned gway-001 transport")
adapter = ProviderTransport(MultiNodeTransport({NODE: CheckedNodeTransport(candidates[0])}))
read = {"operation": "provider_read", "provider": "agentops", "tool": "status", "arguments": {}}
# provider_select_tool is an Odoo-only extension. Use standard AgentOps discovery.
prime = {"operation": "provider_select", "providers": ["agentops"]}
stage = "preflight"

def require_status(reply):
    if not isinstance(reply, dict) or reply.get("isError", False) is not False:
        raise ValueError("invalid AgentOps status envelope")
    content = reply.get("content")
    if (not isinstance(content, list) or len(content) != 1
            or not isinstance(content[0], dict) or content[0].get("type") != "text"):
        raise ValueError("invalid AgentOps status content")
    payload = json.loads(content[0].get("text", ""))
    if not isinstance(payload, dict) or type(payload.get("active")) is not bool:
        raise ValueError("invalid AgentOps status response")

def call():
    start = time.monotonic_ns()
    with open(os.devnull, "w") as silence, redirect_stderr(silence):
        result = adapter.invoke(NODE, read, trusted_scope="read")
    end = time.monotonic_ns()
    require_status(result)
    return round((end - start) / 1e6)

phase_samples = []

def timed_ssh(argv, *, input, capture_output, timeout, check):
    # Run the same pinned SSH argv with local debug enabled. Only numeric
    # timings escape this process; stdout remains the checked broker reply.
    args = [argv[0], "-vv", *argv[1:]]
    start = time.monotonic_ns()
    deadline = time.monotonic() + timeout
    connected = authenticated = first_reply = None
    exec_channel = exec_sent = exec_accepted = None
    channel_open = {}
    channel_confirm = {}
    open_marker = re.compile(rb"debug2: channel ([0-9]{1,5}): send open")
    confirm_marker = re.compile(rb"debug2: channel ([0-9]{1,5}): open confirm rwindow [0-9]+ rmax [0-9]+")
    request_marker = re.compile(rb"debug2: channel ([0-9]{1,5}): request exec confirm 1")
    accept_marker = re.compile(rb"debug2: exec request accepted on channel ([0-9]{1,5})")
    output, pending = bytearray(), bytearray()
    stderr_size = 0
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc, selectors.DefaultSelector() as sel:
        try:
            proc.stdin.write(input)
            proc.stdin.close()
            sel.register(proc.stdout, selectors.EVENT_READ, "reply")
            sel.register(proc.stderr, selectors.EVENT_READ, "trace")
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("pinned SSH phase probe timed out")
                for key, _ in sorted(sel.select(remaining), key=lambda event: event[0].data == "reply"):
                    chunk = os.read(key.fd, 4096)
                    stamp = time.monotonic_ns()
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    if key.data == "reply":
                        if first_reply is None:
                            first_reply = stamp
                        output.extend(chunk)
                        if len(output) > 131072:
                            raise ValueError("SSH phase probe reply too large")
                        continue
                    stderr_size += len(chunk)
                    if stderr_size > 65536:
                        raise ValueError("SSH phase probe trace too large")
                    pending.extend(chunk)
                    lines = pending.split(b"\n")
                    pending = bytearray(lines.pop())
                    for line in lines:
                        line = line.strip()
                        message = line.removeprefix(b"debug1: ")
                        if message == b"Connection established." and connected is None:
                            connected = stamp
                        if message.startswith((b"Authenticated to ", b"Authentication succeeded (")) and authenticated is None:
                            authenticated = stamp
                        if mark := open_marker.fullmatch(line):
                            channel_open.setdefault(mark[1], stamp)
                        if mark := confirm_marker.fullmatch(line):
                            channel_confirm.setdefault(mark[1], stamp)
                        if exec_channel is None and (mark := request_marker.fullmatch(line)):
                            exec_channel, exec_sent = mark[1], stamp
                        if (exec_channel is not None and exec_accepted is None
                                and (mark := accept_marker.fullmatch(line)) and mark[1] == exec_channel):
                            exec_accepted = stamp
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
            if code:
                raise subprocess.CalledProcessError(code, "pinned-ssh")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    end = time.monotonic_ns()
    def ms(a, b):
        if a is None or b is None or b < a:
            return None
        return round((b - a) / 1e6)
    post_auth_ms = ms(authenticated, first_reply)
    paired = paired_status_phases(input, output, post_auth_ms)
    # An ACK marks a channel reply at the SSH client, not an exact timestamp
    # for the server's fork or the start of the Python process. If a build
    # omits these events, or pipe readiness obscures order, don't estimate.
    exec_phases = None
    events = (authenticated, exec_sent, exec_accepted, first_reply)
    if all(event is not None for event in events) and list(events) == sorted(events):
        exec_phases = {"auth_to_exec_request_ms": ms(authenticated, exec_sent),
                       "exec_request_to_ack_ms": ms(exec_sent, exec_accepted),
                       "exec_ack_to_first_reply_ms": ms(exec_accepted, first_reply)}
    channel_phases = None
    opened, confirmed = channel_open.get(exec_channel), channel_confirm.get(exec_channel)
    channel_events = (authenticated, opened, confirmed, exec_sent)
    if all(event is not None for event in channel_events) and list(channel_events) == sorted(channel_events):
        channel_phases = {"auth_to_open_ms": ms(authenticated, opened),
                          "open_to_confirm_ms": ms(opened, confirmed),
                          "confirm_to_exec_ms": ms(confirmed, exec_sent)}
    phase_samples.append({"connect_ms": ms(start, connected),
                          "handshake_auth_ms": ms(connected, authenticated),
                          "auth_to_first_reply_ms": post_auth_ms,
                          "reply_to_exit_ms": ms(first_reply, end),
                          "paired_001": paired, "ssh_exec": exec_phases,
                          "ssh_channel": channel_phases})
    return subprocess.CompletedProcess("pinned-ssh", code, bytes(output), b"")

def fresh():
    global stage
    stage = "fresh_read"
    if _SCOPE.get() is not None:
        raise RuntimeError("Unexpected SSH master on fresh probe")
    original = transport_service.SSHTransport
    try:
        transport_service.SSHTransport = lambda node: SSHTransport(node, run=timed_ssh)
        return call()
    finally:
        transport_service.SSHTransport = original

def assert_master():
    session = _SCOPE.get()
    if session is None or session.last is None:
        raise RuntimeError("No request-local SSH master")
    before = os.stat(session.path, follow_symlinks=False)
    if not stat.S_ISSOCK(before.st_mode):
        raise RuntimeError("Invalid SSH master socket")
    args = session.last
    check = subprocess.run(args[:-2] + ["-O", "check", args[-2]], timeout=3,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if check.returncode:
        raise RuntimeError("SSH master not available")
    return (before.st_dev, before.st_ino)

def warm():
    global stage
    with read_request_scope({"node": NODE}):
        stage = "warm_discovery"
        adapter.invoke(NODE, prime, trusted_scope="read")
        stage = "master_before_read"
        before = assert_master()
        stage = "reused_read"
        elapsed = call()
        stage = "master_after_read"
        if assert_master() != before:
            raise RuntimeError("SSH master changed during the probe")
        return elapsed

os.environ["GWAY_MCP_READ_SSH_MUX_001"] = "1"  # isolated benchmark process only
pairs = []
try:
    for i in range(4):
        if i % 2:
            reuse, cold = warm(), fresh()
        else:
            cold, reuse = fresh(), warm()
        pairs.append({"fresh_ms": cold, "reused_ms": reuse})
    # The prior local benchmark master is scoped to warm() and closed on exit.
    # Reconnect after an idle interval, without touching the production pool.
    warm()
    time.sleep(16)
    reconnect_ms = fresh()
    reconnect_phases = phase_samples.pop()
    if any(reconnect_phases[k] is None for k in ("connect_ms", "handshake_auth_ms", "paired_001")):
        raise ValueError("fresh reconnect evidence missing")
except (OSError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
    safe = {"Unexpected SSH master on fresh probe", "No request-local SSH master",
            "Invalid SSH master socket", "SSH master not available",
            "SSH master changed during the probe", "invalid AgentOps status envelope",
            "invalid AgentOps status content", "invalid AgentOps status response",
            "SSH phase probe reply too large", "SSH phase probe trace too large",
            "fresh reconnect evidence missing"}
    message = str(exc)
    raise SystemExit(f"Paired pinned transport probe failed at {stage}: " +
                     (message if message in safe else type(exc).__name__)) from None
if len(phase_samples) != len(pairs) or any(p["paired_001"] is None for p in phase_samples):
    raise SystemExit("Missing or invalid paired 001 status timings")
print("watchtower_ssh_comparison=" + json.dumps({
    "pairs": pairs,
    "fresh_phases": phase_samples,
    "reconnect_after_idle": {"idle_seconds": 16, "elapsed_ms": reconnect_ms,
                             "phases": reconnect_phases},
    "fresh_median_ms": statistics.median(p["fresh_ms"] for p in pairs),
    "reused_median_ms": statistics.median(p["reused_ms"] for p in pairs),
    "median_paired_delta_ms": statistics.median(p["fresh_ms"] - p["reused_ms"] for p in pairs),
}, sort_keys=True))
PY
  exit 0
fi


if [ "$mode" = status_concurrency ]; then
  # Read only the existing service journal; do not output raw trace records.
  python3 -I - "$4" "$5" <<'PY'
import json
from itertools import groupby
import re
import subprocess
import sys
import time

MAX_ROWS = 20001
MAX_BYTES = 16 * 1024 * 1024
PADDING = 120
PREFIX = '{"schema":"agentops-mcp-trace/v1",'


def summarize(lines, start, end):
    entries = {}
    rows = size = malformed = 0
    for line in lines:
        rows += 1
        size += len(line)
        if rows >= MAX_ROWS or size > MAX_BYTES:
            raise ValueError("passive journal window exceeds collection limit")
        row = json.loads(line)
        raw = row.get("MESSAGE")
        if not isinstance(raw, str) or not raw.startswith(PREFIX):
            continue
        try:
            trace = json.loads(raw)
            if trace.get("node") != "gway-001" or trace.get("tool") != "status":
                continue
            stage = trace["stage"]
            if stage == "transport" and trace.get("scope") != "read":
                continue
            if stage not in ("transport", "returned", "uncertain"):
                continue
            ident = trace["trace_id"]
            stamp = int(row["__REALTIME_TIMESTAMP"])
            if not re.fullmatch(r"[0-9a-f]{32}", ident) or not (start - PADDING) * 1000000 <= stamp <= (end + PADDING) * 1000000:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            malformed += 1
            continue
        slot = entries.setdefault(ident, [[], []])
        slot[0 if stage == "transport" else 1].append((stamp, stage))

    a, b = start * 1000000, end * 1000000
    started = matched = incomplete = conflict = uncertain = 0
    events = [(a, 0)]
    for starts, terminals in entries.values():
        starts_in_window = [v for v in starts if a <= v[0] < b]
        started += len(starts_in_window)
        if len(starts) != 1 or len(terminals) != 1:
            incomplete += len(starts_in_window)
            if len(starts) > 1 or len(terminals) > 1:
                conflict += 1
            continue
        (left, _), (right, outcome) = starts[0], terminals[0]
        if right < left or right - left > PADDING * 1000000:
            incomplete += bool(starts_in_window)
            conflict += 1
            continue
        if starts_in_window:
            matched += 1
            uncertain += outcome == "uncertain"
        if left < b and right >= a:
            events.append((left, 1))
            events.append((max(right, left + 1), -1))

    active = peak = 0
    histogram = {"1": 0, "2_to_4": 0, "5_or_more": 0}
    for stamp, batch in groupby(sorted(events), key=lambda item: item[0]):
        arrivals = 0
        for _, delta in batch:
            active += delta
            arrivals += delta == 1
        if a <= stamp < b:
            if arrivals:
                bucket = "1" if active == 1 else ("2_to_4" if active <= 4 else "5_or_more")
                histogram[bucket] += arrivals
            peak = max(peak, active)
    return {"window_start": start, "window_end": end, "journal_rows": rows,
            "started": started, "matched": matched, "incomplete": incomplete,
            "ambiguous": conflict, "malformed": malformed, "uncertain": uncertain,
            "arrival_concurrency": histogram, "peak_observed": peak}


def main():
    try:
        end, span = map(int, sys.argv[1:])
        now = int(time.time())
        if not 300 <= span <= 86400 or not now - 9 * 86400 <= end <= now - PADDING:
            raise ValueError
        start = end - span
    except ValueError:
        raise SystemExit("invalid passive concurrency window") from None
    argv = ["/usr/bin/timeout", "35", "/usr/bin/sudo", "-n", "/usr/bin/journalctl",
            "--quiet", "--no-pager", "--unit=gway-mcp-gateway.service", "-o", "json",
            "--output-fields=MESSAGE,__REALTIME_TIMESTAMP", "-n", str(MAX_ROWS),
            "--since=@" + str(start - PADDING), "--until=@" + str(end + PADDING)]
    try:
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                result = summarize(proc.stdout, start, end)
            finally:
                proc.stdout.close()
            if proc.wait() != 0:
                raise OSError
    except (OSError, ValueError, TypeError):
        raise SystemExit("passive journal report unavailable or incomplete") from None
    print("watchtower_status_concurrency=" + json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
PY
  exit 0
fi

if [ "$mode" = start ] || [ "$mode" = start_reuse ] || [ "$mode" = start_warm ] || [ "$mode" = start_navigation ]; then
  # The reviewed start payload includes the same gateway transaction as
  # backend publication. Stop delegates to the independent cleanup unit.
  : "${gateway_guard:?missing gateway transaction}"
  operator_deploy_lock_acquire existing
  [ "$(readlink /opt/gway-mcp/current)" = "releases/$sha" ] || exit 3
  health
  [ ! -e "$dropin" ] && [ ! -L "$dropin" ] || exit 3
  if systemctl is-active --quiet "$cleanup.timer"; then
    exit 3
  fi
  # Arm cleanup before writing the transient override, including if SSH/CI dies.
  sudo -n systemd-run --quiet --unit="$cleanup" --on-active=180s \
    /usr/bin/python3 -I -B -c "$gateway_guard
import sys
fd = gateway_transaction(cleanup=True)
os.set_inheritable(fd, True)
os.execv('/bin/sh', ['/bin/sh', '-ec', *sys.argv[1:]])" 'p=/run/systemd/system/gway-mcp-gateway.service.d/96-routing-benchmark.conf
      if [ -f "$p" ] && [ ! -L "$p" ] && /bin/grep -Fxq "$1" "$p"; then
        /bin/rm -- "$p"
        /bin/systemctl daemon-reload
        /bin/systemctl restart gway-mcp-gateway.service
      fi' sh "$marker"
  sudo -n install -d -m 0755 "/run/systemd/system/$unit.d"
  {
    printf '%s\n[Service]\nEnvironment=GWAY_MCP_ROUTE_TIMING=1\n' "$marker"
    if [ "$mode" = start_reuse ]; then
      printf '%s\n' 'Environment=GWAY_MCP_READ_SSH_MUX_001=1'
    elif [ "$mode" = start_warm ]; then
      printf '%s\n' 'Environment=GWAY_MCP_WARM_AGENTOPS_STATUS_001=1'
    elif [ "$mode" = start_navigation ]; then
      printf '%s\n' 'Environment=GWAY_MCP_WARM_ANDROID_NAVIGATION_001=1'
    fi
  } | sudo -n tee "$dropin" >/dev/null
  sudo -n systemctl daemon-reload
  sudo -n systemctl restart "$unit"
  wait_health
  invocation=$(systemctl show "$unit" --property=InvocationID --value)
  case "$invocation" in *[!0-9a-f]*|'') exit 3 ;; esac
  [ "${#invocation}" -eq 32 ] || exit 3
  printf 'routing_invocation=%s\n' "$invocation"
  printf 'watchtower_routing_timers=ready\n'
  if [ "$mode" = start_reuse ]; then
    # Confirm systemd loaded this run's own drop-in without exposing its environment.
    systemctl show "$unit" --property=DropInPaths --value | tr ' ' '\n' | grep -Fxq "$dropin"
    printf 'watchtower_read_ssh_reuse_trial=ready\n'
  elif [ "$mode" = start_warm ]; then
    systemctl show "$unit" --property=DropInPaths --value | tr ' ' '\n' | grep -Fxq "$dropin"
    printf 'watchtower_warm_status_trial=ready\n'
  elif [ "$mode" = start_navigation ]; then
    systemctl show "$unit" --property=DropInPaths --value | tr ' ' '\n' | grep -Fxq "$dropin"
    printf 'watchtower_warm_navigation_trial=ready\n'
  fi
  exit 0
fi

[ -f "$dropin" ] && [ ! -L "$dropin" ] && grep -Fxq "$marker" "$dropin" || exit 3
invocation=$(systemctl show "$unit" --property=InvocationID --value)
case "$invocation" in *[!0-9a-f]*|'') exit 3 ;; esac
[ "${#invocation}" -eq 32 ] || exit 3
[ "$invocation" = "$4" ] || exit 3
# Process only this ephemeral gateway instance and emit aggregate numbers only.
sudo -n journalctl --quiet --no-pager -o cat -n 2000 "_SYSTEMD_INVOCATION_ID=$invocation" |
python3 -c '
import json, statistics, sys
phases = {"discovery_ms": [], "forwarding_ms": []}
prefix = "gway_mcp_directed_timing "
count, incomplete = 0, 0
warm, android = {}, {}
android_limits = {k: 120000 for k in (
    "discovery_provider_ms", "forward_transport_ms", "node_dispatch_ms",
    "provider_initialize_ms", "provider_list_ms", "provider_handler_ms", "usb_ms",
    "usb_input_ms")}
android_limits["usb_calls"] = 16
warm_prefixes = {"gway_mcp_warm_status_ssh ": "warm_status",
                 "gway_mcp_warm_navigation_ssh ": "warm_navigation"}
for line in sys.stdin:
    warm_prefix = next((p for p in warm_prefixes if line.startswith(p)), None)
    if warm_prefix is not None:
        try:
            event = json.loads(line[len(warm_prefix):])
            if type(event) is not dict or set(event) != {"mode", "outcome", "setup_ms", "elapsed_ms"}:
                continue
            mode, outcome = event["mode"], event["outcome"]
            if mode not in ("cold", "reused", "recovered", "fresh_busy", "fresh_lock_busy",
                            "fresh_setup_unavailable") or outcome not in ("ok", "error"):
                continue
            if any(type(event[k]) is not int or not 0 <= event[k] <= 120000
                   for k in ("setup_ms", "elapsed_ms")):
                continue
            lane = warm.setdefault(warm_prefixes[warm_prefix], {})
            stats = lane.setdefault(mode, {"ok": [], "error": 0, "setup_ms": []})
            if outcome == "ok":
                stats["ok"].append(event["elapsed_ms"])
                stats["setup_ms"].append(event["setup_ms"])
            else:
                stats["error"] += 1
        except (ValueError, TypeError):
            pass
        continue
    if not line.startswith(prefix):
        continue
    try:
        event = json.loads(line[len(prefix):])
        if not isinstance(event, dict) or set(event) not in (
                set(phases) | {"outcome"}, set(phases) | {"outcome", "android_path"}):
            continue
        if event["outcome"] != "forwarded":
            incomplete += 1
            continue
        if any(type(event[p]) is not int or not 0 <= event[p] <= 120000 for p in phases):
            continue
        for p in phases:
            phases[p].append(event[p])
        count += 1
        details = event.get("android_path")
        if type(details) is dict and details.get("kind") in ("status", "navigation"):
            lane = android.setdefault(details["kind"], {})
            for key in phases:
                lane.setdefault(key, []).append(event[key])
            for k, limit in android_limits.items():
                value = details.get(k)
                if type(value) is int and 0 <= value <= limit:
                    lane.setdefault(k, []).append(value)
    except ValueError:
        continue
result = {"forwarded": count, "incomplete": incomplete}
for p, values in phases.items():
    result[p] = {"median": statistics.median(values), "max": max(values)} if values else None
for lane, modes in warm.items():
    result[lane] = {
        mode: {"ok": len(row["ok"]), "error": row["error"],
               "median_ms": statistics.median(row["ok"]) if row["ok"] else None,
               "max_ms": max(row["ok"]) if row["ok"] else None,
               "setup_median_ms": statistics.median(row["setup_ms"]) if row["ok"] else None}
        for mode, row in modes.items()
    }
if android:
    result["android_path"] = {
        kind: {key: {"samples": len(values), "median": statistics.median(values),
                     "max": max(values)} for key, values in lane.items()}
        for kind, lane in android.items()
    }
print("watchtower_routing_summary=" + json.dumps(result, sort_keys=True))
if not count:
    raise SystemExit("No completed directed MCP calls recorded in the benchmark window")
'
