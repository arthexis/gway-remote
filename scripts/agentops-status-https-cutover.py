#!/usr/bin/env python3
"""Owner-dispatched rollout for exactly AgentOps status from gway-001."""
import base64
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path("/etc/gway-agentops-status-channel")
UNITS = Path("/etc/systemd/system")
WORKER = "gway-agentops-status-channel.service"
GATEWAY = "gway-mcp-gateway.service"
DROP = UNITS / (GATEWAY + ".d") / "96-agentops-status-channel.conf"
STAGED = Path("/opt/gway-mcp/current")
NODE = "gway-001"
PORT = 19443
SSH = ("/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ConnectTimeout=8", "gelectriic.com")
RUNTIME = "96f91a037ebd7237facb0bfb8d03b5256129a4b0"
ROLE = {"node": "arthe", "watchtower": "ubuntu"}
LOCAL = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def run(*args, data=None, limit=15):
    # Capture outputs from helpers; emit only the whitelisted receipt from main.
    return subprocess.run(args, input=data, check=True, capture_output=True, timeout=limit).stdout


def admin(*args, limit=15):
    return run("/usr/bin/sudo", "-n", *args, limit=limit)


def private(value):
    addr = ipaddress.IPv4Address(value)
    if not any(addr in ipaddress.IPv4Network(net) for net in LOCAL):
        raise ValueError("not a private IPv4 endpoint")
    return str(addr)


def verify_runtime(role, runtime=RUNTIME):
    if pwd.getpwuid(os.geteuid()).pw_name != ROLE[role] or os.geteuid() == 0:
        raise PermissionError("wrong operator account")
    if (run("/bin/hostname", "-s").decode().strip() == NODE) != (role == "node"):
        raise PermissionError("wrong host")
    if os.readlink(STAGED) != "releases/" + runtime:
        raise ValueError("unexpected active release")


def route(local=None, destination=None):
    def inspect(*args):
        return json.loads(run("/usr/sbin/ip", "-j", *args))
    link, = inspect("-details", "link", "show", "dev", "gway")
    if link["linkinfo"]["info_kind"] != "wireguard" or "UP" not in link["flags"]:
        raise ValueError("WireGuard not active")
    owned, = [private(a["local"]) for row in inspect("-4", "addr", "show", "dev", "gway")
              for a in row["addr_info"] if a["family"] == "inet"]
    if local is not None and owned != private(local):
        raise ValueError("WireGuard bind is not owned locally")
    if destination is None:
        pinned, = inspect("-4", "route", "show", "dev", "gway")
        net = ipaddress.ip_network(pinned["dst"])
        if net.prefixlen != 32:
            raise ValueError("not a pinned peer route")
        destination = str(net.network_address)
    destination = private(destination)
    row, = inspect("-4", "route", "get", destination)
    if row["dev"] != "gway" or row.get("prefsrc") != owned or owned == destination:
        raise ValueError("unexpected peer route")
    return owned, destination


def cert(path, kind, addr=None):
    subject = "GWay 001 AgentOps status" if kind == "node" else "GWay Watchtower AgentOps status"
    purpose = "clientAuth" if kind == "node" else "serverAuth"
    options = ["-addext", "subjectAltName=IP:" + private(addr)] if addr else []
    run("/usr/bin/openssl", "req", "-new", "-x509", "-newkey", "ec",
        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "30",
        "-subj", "/CN=" + subject, "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "keyUsage=critical,digitalSignature", "-addext",
        "extendedKeyUsage=" + purpose, *options, "-keyout", str(path / "leaf.key"),
        "-out", str(path / "leaf.pem"))
    return public_cert((path / "leaf.pem").read_bytes())


def public_cert(pem):
    if not re.fullmatch(rb"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]{20,4000}-----END CERTIFICATE-----\n?", pem):
        raise ValueError("invalid public certificate")
    ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    return pem


def require_absent(path):
    # This path is root-owned and its metadata (but never contents) is checked
    # before writing. Refuse previous attempts, symlinks and foreign files.
    r = subprocess.run(("/usr/bin/sudo", "-n", "/usr/bin/stat", "--", str(path)),
                       capture_output=True, text=True, timeout=5, env={"LC_ALL": "C"})
    if r.returncode != 1 or "No such file or directory" not in r.stderr:
        raise ValueError("path exists or its absence could not be established")


def install_file(source, dest, group, mode):
    admin("/usr/bin/install", "-o", "root", "-g", group, "-m", mode, str(source), str(dest))


def put(path, name, payload):
    p = path / name
    p.write_bytes(payload)
    return p


def systemctl(*args, limit=18):
    return admin("/usr/bin/systemctl", *args, limit=limit)


def health():
    for _ in range(8):
        try:
            with urlopen("http://127.0.0.1:19010/mcp", timeout=2) as reply:
                reply.read(0)
        except HTTPError as e:
            if e.code == 405:
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError("gateway health")


def watchtower(spec, workspace):
    verify_runtime("watchtower")
    if set(spec) != {"node_ip", "watchtower_ip", "client_cert"}:
        raise ValueError("unexpected setup input")
    bind, peer = route(spec["watchtower_ip"], spec["node_ip"])
    require_absent(ROOT)
    require_absent(DROP)
    pem = public_cert(base64.b64decode(spec["client_cert"], validate=True))
    key_id = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.decode())).hexdigest()
    server = cert(workspace, "watchtower", bind)
    client_file = put(workspace, "node-trust.pem", pem)
    run("/usr/bin/openssl", "verify", "-purpose", "sslclient", "-CAfile", str(client_file), str(client_file))
    health()
    env = put(workspace, "watchtower.env", (
        "GWAY_AGENTOPS_STATUS_CHANNEL=1\n"
        f"GWAY_AGENTOPS_STATUS_BIND={bind}:{PORT}\n"
        f"GWAY_AGENTOPS_STATUS_NODE_PEER={peer}\n"
        f"GWAY_AGENTOPS_STATUS_SERVER_CERT={ROOT}/server.pem\n"
        f"GWAY_AGENTOPS_STATUS_SERVER_KEY={ROOT}/server.key\n"
        f"GWAY_AGENTOPS_STATUS_CLIENT_CA={ROOT}/client-ca.pem\n"
        f"GWAY_AGENTOPS_STATUS_CLIENT_PIN={key_id}\n"
    ).encode())
    conf = put(workspace, "override.conf", f"[Service]\nEnvironmentFile={ROOT}/watchtower.env\n".encode())
    admin("/usr/bin/install", "-d", "-o", "root", "-g", "gway-mcp-read", "-m", "0750", str(ROOT))
    install_file(workspace / "leaf.pem", ROOT / "server.pem", "gway-mcp-read", "0640")
    install_file(workspace / "leaf.key", ROOT / "server.key", "gway-mcp-read", "0640")
    install_file(client_file, ROOT / "client-ca.pem", "gway-mcp-read", "0640")
    install_file(env, ROOT / "watchtower.env", "gway-mcp-read", "0640")
    if DROP.parent.is_symlink():
        raise ValueError("unexpected drop-in directory symlink")
    if not DROP.parent.is_dir():
        admin("/usr/bin/install", "-d", "-o", "root", "-g", "root", "-m", "0755", str(DROP.parent))
    install_file(conf, DROP, "root", "0644")
    try:
        systemctl("daemon-reload")
        systemctl("restart", GATEWAY)
        health()
        # Require the exact private socket; loopback MCP health alone is not enough.
        import socket
        with socket.create_connection((bind, PORT), timeout=2):
            pass
    except Exception:
        admin("/usr/bin/rm", "--", str(DROP))
        systemctl("daemon-reload")
        systemctl("restart", GATEWAY)
        health()
        raise RuntimeError("gateway reverted to SSH after unhealthy activation") from None
    print("cutover_public=" + base64.b64encode(server).decode(), flush=True)


def worker_exec():
    return ("/usr/bin/python3", "-I", str(STAGED / "run.py"),
            "agentops_status_channel")


def remote(phase, spec=None, runtime=RUNTIME):
    if phase not in ("watchtower", "watchtower-evidence", "watchtower-stage-v2", "watchtower-verify-v2",
                     "watchtower-stage-v3", "watchtower-ready-v3", "watchtower-verify-v3",
                     "watchtower-rollback-v3", "watchtower-enable-task-status",
                     "watchtower-rollback-task-status", "watchtower-verify-task-status",
                     "watchtower-verify-task-status-current", "watchtower-trace-task-status",
                     "watchtower-inspect-task-status", "watchtower-task-startup-evidence",
                     "watchtower-enable-scheduled-get", "watchtower-verify-scheduled-get",
                     "watchtower-rollback-scheduled-get", "watchtower-preflight-scheduled-get",
                     *("watchtower-" + phase for phase in NEXT_ROUTE_PHASES)):
        raise ValueError("unreviewed Watchtower operation")
    # Fixed operator workflow, strict known_hosts, no credential in arguments.
    script = "SPEC = " + repr(spec) + "\n" + Path(__file__).read_text()
    command = 'test "$(id -un)" = ubuntu && /usr/bin/python3 -I - ' + phase + " " + runtime
    limit = 100 if phase.startswith("watchtower-enable-") else 55
    return run(*SSH, command, data=script.encode(), limit=limit)


def watchtower_evidence():
    verify_runtime("watchtower")
    only = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                 "-u", GATEWAY, "--since", "10 minutes ago", "-n", "500")
    for line in only.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if (isinstance(row, dict) and row.get("schema") == "agentops-mcp-trace/v1"
                and row.get("stage") == "returned" and row.get("transport") == "https"
                and row.get("node") == NODE and row.get("tool") == "status"
                and row.get("scope") == "read"):
            print("cutover_https_return=verified")
            return
    raise RuntimeError("no recent successful HTTPS status in gateway journal")


def activate_node(workspace):
    verify_runtime("node")
    local, peer = route()
    require_absent(ROOT)
    require_absent(UNITS / WORKER)
    node_cert = cert(workspace, "node")
    spec = {"node_ip": local, "watchtower_ip": peer,
            "client_cert": base64.b64encode(node_cert).decode()}
    out = remote("watchtower", spec)
    matches = [line.split(b"=", 1)[1] for line in out.splitlines()
               if line.startswith(b"cutover_public=")]
    if len(matches) != 1:
        raise ValueError("no unique Watchtower receipt")
    server_cert = public_cert(base64.b64decode(matches[0], validate=True))
    server_file = put(workspace, "server-trust.pem", server_cert)
    run("/usr/bin/openssl", "verify", "-purpose", "sslserver", "-verify_ip", peer,
        "-CAfile", str(server_file), str(server_file))
    origin = f"https://{peer}:{PORT}"
    tls = ("--origin", origin, "--local-wireguard-address", local, "--server-ca",
           str(server_file), "--cert", str(workspace / "leaf.pem"),
           "--key", str(workspace / "leaf.key"))
    try:
        run(*worker_exec(), *tls, "--probe", limit=9)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("001 private TLS probe failed; no worker installed") from None
    unit = STAGED / "deploy/mcp-bearer" / WORKER
    if not unit.is_file() or unit.is_symlink():
        raise ValueError("reviewed staged worker unit missing")
    env = put(workspace, "worker.env", ("GWAY_AGENTOPS_STATUS_ORIGIN=" + origin
              + "\nGWAY_AGENTOPS_STATUS_LOCAL_WG=" + local + "\n").encode())
    admin("/usr/bin/install", "-d", "-o", "root", "-g", "arthe", "-m", "0750", str(ROOT))
    install_file(workspace / "leaf.pem", ROOT / "node.pem", "arthe", "0640")
    install_file(workspace / "leaf.key", ROOT / "node.key", "arthe", "0640")
    install_file(server_file, ROOT / "server-ca.pem", "arthe", "0640")
    install_file(env, ROOT / "worker.env", "arthe", "0640")
    install_file(unit, UNITS / WORKER, "root", "0644")
    systemctl("daemon-reload")
    systemctl("start", WORKER)
    systemctl("is-active", "--quiet", WORKER)
    print("cutover_worker=started_not_enabled", flush=True)


V2_FLAG = b"GWAY_AGENTOPS_STATUS_EXTENDED_READS=1"
_V2_ENVS = {
    "node": ("worker.env", "arthe", {
        b"GWAY_AGENTOPS_STATUS_ORIGIN", b"GWAY_AGENTOPS_STATUS_LOCAL_WG",
    }),
    "watchtower": ("watchtower.env", "gway-mcp-read", {
        b"GWAY_AGENTOPS_STATUS_CHANNEL", b"GWAY_AGENTOPS_STATUS_BIND",
        b"GWAY_AGENTOPS_STATUS_NODE_PEER", b"GWAY_AGENTOPS_STATUS_SERVER_CERT",
        b"GWAY_AGENTOPS_STATUS_SERVER_KEY", b"GWAY_AGENTOPS_STATUS_CLIENT_CA",
        b"GWAY_AGENTOPS_STATUS_CLIENT_PIN",
    }),
}


def v2_environment(raw, role):
    """Preserve exact existing values and reject overrides or unexpected settings."""
    _, _, expected = _V2_ENVS[role]
    if not 0 < len(raw) < 4096 or not raw.endswith(b"\n"):
        raise ValueError("invalid dedicated environment")
    rows = raw.splitlines()
    if len(rows) != len(set(row.partition(b"=")[0] for row in rows)):
        raise ValueError("duplicate environment key")
    for row in rows:
        if not re.fullmatch(rb"[A-Z0-9_]+=[A-Za-z0-9_./:-]+", row):
            raise ValueError("unexpected environment entry")
    keys = set(row.partition(b"=")[0] for row in rows)
    if keys == expected:
        return raw + V2_FLAG + b"\n"
    if keys == expected | {V2_FLAG.partition(b"=")[0]} and V2_FLAG in rows:
        return raw
    raise ValueError("unexpected environment keys or existing override")


def read_v2_config(role):
    name, group, _ = _V2_ENVS[role]
    target = ROOT / name
    meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(target))
    if meta.strip() != f"regular file:0:{group}:640".encode():
        raise ValueError("unexpected dedicated environment ownership")
    return target, group, admin("/usr/bin/cat", "--", str(target))


def stage_v2(role):
    verify_runtime(role)
    target, group, raw = read_v2_config(role)
    payload = v2_environment(raw, role)
    if payload != raw:
        next_file = target.with_name(target.name + ".v2-next")
        require_absent(next_file)
        with tempfile.TemporaryDirectory(prefix="gway-status-v2-") as directory:
            local_file = put(Path(directory), target.name, payload)
            install_file(local_file, next_file, group, "0640")
        admin("/usr/bin/mv", "-T", "--", str(next_file), str(target))
    print(f"cutover_v2_staged={role}", flush=True)


def verify_v2(runtime):
    verify_runtime("watchtower", runtime)
    journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                    "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
    counts = {"android_status": 0, "github_workflow_status": 0}
    for line in journal.decode(errors="replace").splitlines():
        match = re.fullmatch(r"gway_outbound_read operation=(android_status|github_workflow_status) "
                             r"outcome=returned elapsed_ms=[0-9]{1,5}", line)
        if match:
            counts[match[1]] += 1
    print("cutover_v2_evidence=" + json.dumps(counts, sort_keys=True), flush=True)



V3_STAGE_RUNTIME = "28324a936b0bcbcb01fb61c1963eb4cedcfc0148"
V3_FLAG = b"GWAY_AGENTOPS_STATUS_PAGE_READS=1"
V3_DROP_CONTENT = b"[Service]\nEnvironment=" + V3_FLAG + b"\n"


def v3_drop(role):
    service = WORKER if role == "node" else GATEWAY
    return UNITS / (service + ".d") / "97-agentops-page-reads.conf"


def service_flag(service, flag, pid=None):
    if pid is None:
        pid = run("/usr/bin/systemctl", "show", "-p", "MainPID", "--value", service).strip()
    if not re.fullmatch(rb"[1-9][0-9]{0,8}", pid):
        raise RuntimeError("expected active HTTPS service")
    result = subprocess.run(("/usr/bin/sudo", "-n", "/usr/bin/grep", "-zFxq",
                             flag.decode("ascii"), f"/proc/{pid.decode()}/environ"),
                            capture_output=True, timeout=5)
    if result.returncode not in (0, 1) or (result.returncode == 1 and result.stderr):
        raise PermissionError("could not verify HTTPS flag")
    return result.returncode == 0


def exact_v3_drop(path):
    meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(path))
    if meta.strip() != b"regular file:0:root:644" or admin("/usr/bin/cat", "--", str(path)) != V3_DROP_CONTENT:
        raise PermissionError("unreviewed HTTPS flag file")


def stage_v3(role, runtime):
    verify_runtime(role, runtime)
    service = WORKER if role == "node" else GATEWAY
    if not service_flag(service, V2_FLAG):
        raise RuntimeError("v2 must be active")
    path = v3_drop(role)
    if path.exists() or path.is_symlink():
        exact_v3_drop(path)
    else:
        require_absent(path)
        if not path.parent.exists() and not path.parent.is_symlink():
            require_absent(path.parent)
            admin("/usr/bin/install", "-d", "-o", "root", "-g", "root", "-m", "0755", str(path.parent))
        meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(path.parent))
        if not re.fullmatch(rb"directory:0:root:75[05]", meta.strip()):
            raise PermissionError("untrusted service drop-in directory")
        staged = path.with_suffix(".next")
        require_absent(staged)
        try:
            with tempfile.TemporaryDirectory(prefix="gway-status-v3-") as tmp:
                local = put(Path(tmp), path.name, V3_DROP_CONTENT)
                install_file(local, staged, "root", "0644")
            admin("/usr/bin/mv", "-T", "--", str(staged), str(path))
        finally:
            admin("/usr/bin/rm", "-f", "--", str(staged))
        exact_v3_drop(path)
    systemctl("daemon-reload")
    print(f"cutover_v3_staged={role}", flush=True)


def watchtower_ready_v3(runtime):
    verify_runtime("watchtower", runtime)
    exact_v3_drop(v3_drop("watchtower"))
    if not (service_flag(GATEWAY, V2_FLAG) and service_flag(GATEWAY, V3_FLAG)):
        raise RuntimeError("staged flags are not loaded on Watchtower")
    health()
    print("cutover_v3_watchtower=ready", flush=True)


def rollback_v3(role, runtime):
    verify_runtime(role, runtime)
    path = v3_drop(role)
    exact_v3_drop(path)
    admin("/usr/bin/rm", "--", str(path))
    systemctl("daemon-reload")
    if role == "node":
        systemctl("restart", WORKER)
        systemctl("is-active", "--quiet", WORKER)
        if not service_flag(WORKER, V2_FLAG) or service_flag(WORKER, V3_FLAG):
            raise RuntimeError("worker did not restore v2")
    # Do not restart the gateway solely to disable v3. With a v2-only
    # worker no assignment can be handed off; the drop-in is gone on restart.
    print(f"cutover_v3_rolled_back={role}", flush=True)


def restart_v3(runtime):
    verify_runtime("node", runtime)
    if b"cutover_v3_watchtower=ready" not in remote("watchtower-ready-v3", runtime=runtime).splitlines():
        raise RuntimeError("gateway readiness not verified")
    path = v3_drop("node")
    exact_v3_drop(path)
    systemctl("is-enabled", "--quiet", WORKER)
    if service_flag(WORKER, V3_FLAG):
        print("cutover_v3_worker=already_active", flush=True)
        return
    try:
        systemctl("restart", WORKER)
        systemctl("is-active", "--quiet", WORKER)
        if not (service_flag(WORKER, V2_FLAG) and service_flag(WORKER, V3_FLAG)):
            raise RuntimeError("worker did not load staged flags")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        rollback_v3("node", runtime)
        raise RuntimeError("worker start failed; v2 restored") from None
    print("cutover_v3_worker=restarted", flush=True)


def verify_v3(runtime):
    verify_runtime("watchtower", runtime)
    journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                    "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
    count = sum(re.fullmatch(rb"gway_outbound_read operation=agentops_assignment_candidates "
                             rb"outcome=returned elapsed_ms=[0-9]{1,5}", line) is not None
                for line in journal.splitlines())
    if count < 1:
        raise RuntimeError("no successful assignment HTTPS receipt")
    print(f"cutover_v3_assignments_verified={count}", flush=True)


TASK_FLAG = b"GWAY_AGENTOPS_STATUS_TASK_READS=1"
TASK_CONTENT = b"[Service]\nEnvironment=" + TASK_FLAG + b"\n"
# The runner watchdog rollout updated 001 only; Watchtower retained #960.
TASK_GATEWAY_RUNTIME = "3f31c892c6634f65fe2f37e4b0f4d2ad83a5fce5"
TASK_NODE_RUNTIME = "945dce8f36813efba6ea90c0eaa467e14906133e"
TASK_TRACE_RUNTIME = "f8160586b3330a5c21c22574f73892b4d06c9541"
TASK_PROVIDER_SHA = "53e3dfd05745ff43f4829b84d79dff7021a8ded2"


TASK_STEPS = (
    "runtime", "prior-page-config", "prior-service-flags", "provider",
    "task-drop-check", "staging-path", "stage-install", "stage-rename",
    "stage-cleanup", "staged-drop-check", "remove-drop", "daemon-reload",
    "restart-service", "verify-service-health", "verify-service-flags",
    "verify-http-readiness", "rollback", "remote-receipt",
    "ssh-transport",
)
TASK_ERRORS = ("command-failed", "sudo-denied", "access-denied",
               "timeout", "invalid-state", "io-error", "ssh-failed")


class TaskCutoverError(RuntimeError):
    def __init__(self, role, step, reason):
        if role not in ROLE or step not in TASK_STEPS or reason not in TASK_ERRORS:
            raise ValueError("invalid task diagnostic")
        self.receipt = f"task_status_failure host={role} stage={step} reason={reason}"
        super().__init__(self.receipt)


@contextmanager
def task_step(role, step):
    try:
        yield
    except TaskCutoverError:
        raise
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        reason = "command-failed"
        if re.search(rb"sudo:.*(?:password is required|not allowed|not in the sudoers)", stderr, re.I):
            reason = "sudo-denied"
        elif re.search(rb"(?:permission denied|access denied|authentication is required)", stderr, re.I):
            reason = "access-denied"
        raise TaskCutoverError(role, step, reason) from None
    except subprocess.TimeoutExpired:
        raise TaskCutoverError(role, step, "timeout") from None
    except PermissionError:
        raise TaskCutoverError(role, step, "access-denied") from None
    except OSError:
        raise TaskCutoverError(role, step, "io-error") from None
    except (KeyError, ValueError, RuntimeError):
        raise TaskCutoverError(role, step, "invalid-state") from None


def remote_task(phase, runtime):
    try:
        return remote(phase, runtime=runtime)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr if isinstance(exc.stderr, bytes) else b""
        rule = rb"task_status_failure host=watchtower stage=([a-z-]+) reason=([a-z-]+)"
        markers = [match.groups() for line in stderr.splitlines()
                   if (match := re.fullmatch(rule, line))]
        if len(markers) == 1:
            step, reason = (x.decode("ascii") for x in markers[0])
            if step in TASK_STEPS and reason in TASK_ERRORS:
                raise TaskCutoverError("watchtower", step, reason) from None
        reason = "ssh-failed" if exc.returncode == 255 else "command-failed"
        raise TaskCutoverError("watchtower", "ssh-transport", reason) from None
    except subprocess.TimeoutExpired:
        raise TaskCutoverError("watchtower", "ssh-transport", "timeout") from None


def task_service(role):
    return WORKER if role == "node" else GATEWAY


def task_drop(role):
    return UNITS / (task_service(role) + ".d") / "98-agentops-task-reads.conf"


def exact_task_drop(path):
    meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(path))
    if meta.strip() != b"regular file:0:root:644" or admin("/usr/bin/cat", "--", str(path)) != TASK_CONTENT:
        raise PermissionError("unreviewed task status flag file")


def require_task_provider(revision=TASK_PROVIDER_SHA):
    # Match the owner installer's exact current/CLI checks without reading
    # task state or exposing any environment or receipt values.
    root = Path.home() / ".local/share/gway-agent-ops"
    release = root / "releases" / revision
    active = root / "current"
    entry = Path.home() / ".local/bin/agent"
    if (release.is_symlink() or not release.is_dir()
            or not active.is_symlink() or active.resolve(strict=True) != release
            or not entry.is_symlink() or entry.resolve(strict=True) != release / "bin/agent"
            or not (release / "bin/agent-mcp").is_file()):
        raise RuntimeError("verified non-creating task status provider required")


def verify_task_runtime(role, gateway_runtime):
    if gateway_runtime != TASK_GATEWAY_RUNTIME:
        raise ValueError("unreviewed task status runtime")
    verify_runtime(role, TASK_NODE_RUNTIME if role == "node" else gateway_runtime)


def task_process(service):
    raw = run("/usr/bin/systemctl", "show", "-p", "ActiveState", "-p", "InvocationID",
              "-p", "MainPID", service, limit=3)
    info = dict(line.split(b"=", 1) for line in raw.splitlines() if b"=" in line)
    invocation = info.get(b"InvocationID", b"")
    pid = info.get(b"MainPID", b"")
    if (info.get(b"ActiveState") != b"active"
            or not re.fullmatch(rb"[0-9a-f]{32}", invocation)
            or invocation == b"0" * 32
            or not re.fullmatch(rb"[1-9][0-9]{0,8}", pid)):
        return None
    return (invocation, pid)


def task_http_ready():
    # Fixed loopback endpoint. No redirects, proxies, or authenticated requests.
    connection = HTTPConnection("127.0.0.1", 19010, timeout=1)
    try:
        connection.request("GET", "/mcp")
        return connection.getresponse().status == 405
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def check_task_service(role, runtime, enabled, previous=None, *, current=False):
    with task_step(role, "runtime"):
        if current:
            # Only read-only verification of a paired, exact main rollout.
            verify_runtime(role, runtime)
        else:
            verify_task_runtime(role, runtime)
    service = task_service(role)
    with task_step(role, "verify-service-flags"):
        process = None
        for _ in range(10):
            current = task_process(service)
            if (current and (previous is None or current[0] != previous[0])
                    and service_flag(service, V2_FLAG, current[1])
                    and service_flag(service, V3_FLAG, current[1])
                    and service_flag(service, TASK_FLAG, current[1]) == enabled
                    and task_process(service) == current):
                process = current
                break
            time.sleep(0.4)
        if process is None:
            raise RuntimeError("no stable service with both existing flags and expected task flag")
    if role == "watchtower":
        with task_step(role, "verify-http-readiness"):
            for _ in range(10):
                if task_process(service) != process:
                    raise RuntimeError("service invocation changed")
                if task_http_ready() and task_process(service) == process:
                    return
                time.sleep(0.4)
            raise RuntimeError("gateway did not become ready")


def task_flag_policy(service):
    process = task_process(service)
    if process is None:
        return False
    check = subprocess.run(("/usr/bin/sudo", "-n", "-l", "--", "/usr/bin/grep",
                            "-zFxq", TASK_FLAG.decode("ascii"),
                            f"/proc/{process[1].decode()}/environ"),
                           capture_output=True, timeout=6)
    return check.returncode == 0


def task_status_config(role, runtime, enable):
    with task_step(role, "runtime"):
        verify_task_runtime(role, runtime)
    service = task_service(role)
    path = task_drop(role)
    with task_step(role, "prior-page-config"):
        exact_v3_drop(v3_drop(role))
    with task_step(role, "prior-service-flags"):
        if not (service_flag(service, V2_FLAG) and service_flag(service, V3_FLAG)):
            raise RuntimeError("existing v3 deployment required")
    if enable:
        with task_step(role, "verify-service-flags"):
            if not task_flag_policy(service):
                raise TaskCutoverError(role, "verify-service-flags", "sudo-denied")
    if enable and role == "node":
        with task_step(role, "provider"):
            require_task_provider()
    exists = path.exists() or path.is_symlink()
    if exists:
        with task_step(role, "task-drop-check"):
            exact_task_drop(path)

    installed_here = False
    try:
        if enable and not exists:
            staged = path.with_suffix(".next")
            with task_step(role, "staging-path"):
                require_absent(staged)
            try:
                with task_step(role, "stage-install"):
                    with tempfile.TemporaryDirectory(prefix="gway-status-task-") as tmp:
                        local = put(Path(tmp), path.name, TASK_CONTENT)
                        install_file(local, staged, "root", "0644")
                with task_step(role, "stage-rename"):
                    admin("/usr/bin/mv", "-T", "--", str(staged), str(path))
                    installed_here = True
            finally:
                if staged.exists():
                    with task_step(role, "stage-cleanup"):
                        admin("/usr/bin/rm", "--", str(staged))
            with task_step(role, "staged-drop-check"):
                exact_task_drop(path)
        elif not enable and exists:
            with task_step(role, "remove-drop"):
                admin("/usr/bin/rm", "--", str(path))

        with task_step(role, "verify-service-health"):
            restart = exists != enable or service_flag(service, TASK_FLAG) != enable
        previous = None
        if restart:
            with task_step(role, "verify-service-flags"):
                previous = task_process(service)
            with task_step(role, "daemon-reload"):
                systemctl("daemon-reload")
            with task_step(role, "restart-service"):
                systemctl("restart", service)
        check_task_service(role, runtime, enable, previous=previous)
    except TaskCutoverError as exc:
        if installed_here:
            try:
                with task_step(role, "rollback"):
                    exact_task_drop(path)
                    admin("/usr/bin/rm", "--", str(path))
                    previous = task_process(service)
                    systemctl("daemon-reload")
                    systemctl("restart", service)
                    check_task_service(role, runtime, False, previous=previous)
            except TaskCutoverError:
                # Preserve the original step as well as the failed rollback.
                print(f"task_status_rollback_failed host={role}", file=sys.stderr, flush=True)
            else:
                print(f"task_status_rollback_ok host={role}", file=sys.stderr, flush=True)
        raise exc
    action = "enabled" if enable else "disabled"
    print(f"task_status_https_{role}={action}", flush=True)


TASK_INSPECT_LABELS = (
    "active", "page_drop", "extended_loaded", "pages_loaded", "task_drop",
    "task_loaded", "task_stage_present", "restart_policy", "reload_policy", "stage_policy", "rename_policy",
    "remove_policy", "task_flag_read_policy",
)


def task_inspection(role, runtime):
    """Read only fixed service metadata and non-executing sudo policy matches."""
    verify_task_runtime(role, runtime)
    service = task_service(role)
    path = task_drop(role)
    stale = path.with_suffix(".next")

    def probe(check):
        try:
            return "yes" if check() else "no"
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
            return "unavailable"

    def sudo_policy(*argv):
        # -l with a command checks authorization without invoking that command.
        check = subprocess.run(("/usr/bin/sudo", "-n", "-l", "--", *argv),
                               capture_output=True, timeout=6)
        return check.returncode == 0

    def task_file():
        if not (path.exists() or path.is_symlink()):
            return False
        exact_task_drop(path)
        return True

    values = (
        probe(lambda: run("/usr/bin/systemctl", "is-active", service).strip() == b"active"),
        probe(lambda: exact_v3_drop(v3_drop(role)) is None),
        probe(lambda: service_flag(service, V2_FLAG)),
        probe(lambda: service_flag(service, V3_FLAG)),
        probe(task_file),
        probe(lambda: service_flag(service, TASK_FLAG)),
        probe(lambda: stale.exists() or stale.is_symlink()),
        probe(lambda: sudo_policy("/usr/bin/systemctl", "restart", service)),
        probe(lambda: sudo_policy("/usr/bin/systemctl", "daemon-reload")),
        probe(lambda: sudo_policy("/usr/bin/install", "-o", "root", "-g", "root", "-m", "0644",
                                  "/tmp/gway-status-task-inspect/" + path.name, str(stale))),
        probe(lambda: sudo_policy("/usr/bin/mv", "-T", "--", str(stale), str(path))),
        probe(lambda: sudo_policy("/usr/bin/rm", "--", str(path))),
        probe(lambda: task_flag_policy(service)),
    )
    return " ".join(f"{key}={value}" for key, value in zip(TASK_INSPECT_LABELS, values))


# Fixed to the single approved retry (run 47675684439). No caller-supplied
# journal window, unit, search patterns, or raw log output.
TASK_EVIDENCE_START = "2026-12-06 16:52:43 UTC"
TASK_EVIDENCE_END = "2026-12-06 16:53:20 UTC"
TASK_EVIDENCE_START_US = 1796575963000000
TASK_EVIDENCE_KINDS = (
    "starting", "started", "stopping", "stopped", "main-exit", "unit-failed",
    "scheduled-restart", "https-listener-unavailable", "python-error", "bind-error",
)


def task_startup_summary(raw):
    events = []
    for line in raw.splitlines():
        try:
            event = json.loads(line)
            ts = int(event["__REALTIME_TIMESTAMP"])
            msg = event["MESSAGE"]
        except (ValueError, TypeError, KeyError):
            continue
        offset = (ts - TASK_EVIDENCE_START_US) // 1000
        if not 0 <= offset <= 37_000 or not isinstance(msg, str):
            continue
        kind = None
        if event.get("_PID") == "1" and event.get("UNIT") == GATEWAY:
            for prefix, tag in (
                ("Starting ", "starting"), ("Started ", "started"),
                ("Stopping ", "stopping"), ("Stopped ", "stopped"),
                (GATEWAY + ": Main process exited", "main-exit"),
                (GATEWAY + ": Failed with result", "unit-failed"),
                (GATEWAY + ": Scheduled restart job", "scheduled-restart"),
            ):
                if msg.startswith(prefix):
                    kind = tag
                    break
        elif event.get("_SYSTEMD_UNIT") == GATEWAY:
            if msg == "agentops_status_channel_unavailable":
                kind = "https-listener-unavailable"
            elif "Address already in use" in msg:
                kind = "bind-error"
            elif msg.startswith(("Traceback ", "PermissionError:", "ValueError:", "RuntimeError:")):
                kind = "python-error"
        if kind is not None:
            events.append((offset, kind))
    return sorted(events)[:30]


def task_startup_evidence(runtime):
    verify_task_runtime("watchtower", runtime)
    raw = admin("/usr/bin/journalctl", "--no-pager", "-o", "json", "-u", GATEWAY,
                "--since", TASK_EVIDENCE_START, "--until", TASK_EVIDENCE_END, "-n", "180")
    events = task_startup_summary(raw)
    for offset, kind in events:
        print(f"task_status_startup offset_ms={offset} event={kind}", flush=True)
    print(f"task_status_startup_count={len(events)}", flush=True)


def inspect_task_startup(runtime):
    verify_task_runtime("node", runtime)
    stdout = remote_task("watchtower-task-startup-evidence", runtime)
    rows = stdout.splitlines()
    if not 1 <= len(rows) <= 31 or rows[-1] != f"task_status_startup_count={len(rows)-1}".encode("ascii"):
        raise RuntimeError("Watchtower startup receipt incomplete")
    allowed = rb"task_status_startup offset_ms=[0-9]{1,5} event=(?:" + (
        "|".join(TASK_EVIDENCE_KINDS).encode("ascii")) + rb")"
    if any(re.fullmatch(allowed, line) is None for line in rows[:-1]):
        raise RuntimeError("Watchtower startup receipt invalid")
    for line in rows:
        print(line.decode("ascii"), flush=True)


def inspect_task_status(runtime):
    print("task_status_inspect_node " + task_inspection("node", runtime), flush=True)
    out = remote_task("watchtower-inspect-task-status", runtime).strip()
    fixed = ("task_status_inspect_watchtower " +
             " ".join(key + r"=(?:yes|no|unavailable)" for key in TASK_INSPECT_LABELS))
    if re.fullmatch(fixed.encode("ascii"), out) is None:
        raise RuntimeError("Watchtower inspection did not return a fixed receipt")
    print(out.decode("ascii"), flush=True)


TASK_ROUTE_COUNTERS = ("ssh_read", "ssh_execute", "ssh_returned",
                       "https_returned", "https_uncertain", "tls_errors")


def task_route_counts(raw):
    counts = dict.fromkeys(TASK_ROUTE_COUNTERS, 0)
    ssh_ids = set()
    returned_ids = set()
    for line in raw.splitlines():
        match = re.fullmatch(rb"gway_outbound_read operation=agentops_task_status "
                             rb"outcome=(returned|uncertain) elapsed_ms=[0-9]{1,6}", line)
        if match:
            counts["https_" + match[1].decode("ascii")] += 1
        elif line == b"agentops_status_channel_connection_error":
            counts["tls_errors"] += 1
        elif line.startswith(b"{"):
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if (not isinstance(row, dict) or row.get("schema") != "agentops-mcp-trace/v1"
                    or row.get("node") != NODE or row.get("tool") != "task_status"):
                continue
            trace_id = row.get("trace_id")
            if not isinstance(trace_id, str) or not re.fullmatch(r"[0-9a-f]{32}", trace_id):
                continue
            scope = row.get("scope")
            if row.get("stage") == "transport" and row.get("transport") == "ssh" and scope in ("read", "execute"):
                counts["ssh_" + scope] += 1
                ssh_ids.add(trace_id)
            elif row.get("stage") == "returned":
                returned_ids.add(trace_id)
    counts["ssh_returned"] = len(ssh_ids & returned_ids)
    return counts


def task_trace_snapshot(role, runtime):
    if runtime != TASK_TRACE_RUNTIME:
        raise ValueError("unreviewed trace runtime")
    verify_runtime(role, runtime)
    service = task_service(role)
    current = task_process(service)
    flags = tuple(int(bool(current and service_flag(service, flag, current[1])))
                  for flag in (V2_FLAG, V3_FLAG, TASK_FLAG))
    established = run("/usr/bin/ss", "-Htn", "state", "established",
                      f"( {'dport' if role == 'node' else 'sport'} = :{PORT} )", limit=5)
    print(f"task_trace_{role} active={int(bool(current))} extended={flags[0]} "
          f"pages={flags[1]} tasks={flags[2]} tls_sockets={len(established.splitlines())}", flush=True)
    if role == "watchtower":
        journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                        "-u", GATEWAY, "--since", "4 minutes ago", "-n", "1000")
        counts = task_route_counts(journal)
        print("task_trace_counts " + " ".join(f"{key}={counts[key]}" for key in TASK_ROUTE_COUNTERS), flush=True)


def trace_task_status(runtime):
    task_trace_snapshot("node", runtime)
    rows = remote_task("watchtower-trace-task-status", runtime).splitlines()
    snapshot = rb"task_trace_watchtower active=[01] extended=[01] pages=[01] tasks=[01] tls_sockets=[0-9]{1,4}"
    counts = b"task_trace_counts " + b" ".join(k.encode("ascii") + rb"=[0-9]{1,4}"
                                               for k in TASK_ROUTE_COUNTERS)
    if len(rows) != 2 or not re.fullmatch(snapshot, rows[0]) or not re.fullmatch(counts, rows[1]):
        raise RuntimeError("unrecognized task trace receipt")
    for row in rows:
        print(row.decode("ascii"), flush=True)


def task_status_phase(phase, runtime):
    if phase == "trace-task-status":
        trace_task_status(runtime)
        return
    if phase == "watchtower-trace-task-status":
        task_trace_snapshot("watchtower", runtime)
        return
    if phase == "inspect-task-startup":
        inspect_task_startup(runtime)
        return
    if phase == "watchtower-task-startup-evidence":
        task_startup_evidence(runtime)
        return
    if phase == "inspect-task-status":
        inspect_task_status(runtime)
        return
    if phase.startswith("watchtower-"):
        if phase == "watchtower-inspect-task-status":
            print("task_status_inspect_watchtower " + task_inspection("watchtower", runtime), flush=True)
        elif phase in ("watchtower-verify-task-status", "watchtower-verify-task-status-current"):
            check_task_service("watchtower", runtime, True,
                               current=phase == "watchtower-verify-task-status-current")
            journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                            "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
            receipts = sum(re.fullmatch(rb"gway_outbound_read operation=agentops_task_status "
                                       rb"outcome=returned elapsed_ms=[0-9]{1,5}", line) is not None
                           for line in journal.splitlines())
            print(f"task_status_https_returned={receipts}", flush=True)
        else:
            task_status_config("watchtower", runtime, phase == "watchtower-enable-task-status")
        return

    if phase == "verify-task-status-current":
        require_task_provider()
        check_task_service("node", runtime, True, current=True)
        receipt = remote_task("watchtower-verify-task-status-current", runtime).strip()
        if re.fullmatch(rb"task_status_https_returned=[1-9][0-9]{0,2}", receipt) is None:
            raise RuntimeError("no verified HTTPS task read")
        print(receipt.decode("ascii"), flush=True)
        return
    with task_step("node", "runtime"):
        verify_task_runtime("node", runtime)
    if phase == "enable-task-status":
        with task_step("node", "provider"):
            require_task_provider()
        with task_step("node", "verify-service-flags"):
            if not task_flag_policy(WORKER):
                raise TaskCutoverError("node", "verify-service-flags", "sudo-denied")
        confirmed = remote_task("watchtower-enable-task-status", runtime).splitlines()
        if confirmed != [b"task_status_https_watchtower=enabled"]:
            raise TaskCutoverError("watchtower", "remote-receipt", "invalid-state")
        try:
            task_status_config("node", runtime, True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            try:
                remote_task("watchtower-rollback-task-status", runtime)
            except TaskCutoverError:
                print("task_status_rollback_failed host=watchtower", file=sys.stderr, flush=True)
            raise
        print("task_status_https_watchtower=enabled", flush=True)
    elif phase == "rollback-task-status":
        task_status_config("node", runtime, False)
        if remote_task("watchtower-rollback-task-status", runtime).splitlines() != [
                b"task_status_https_watchtower=disabled"]:
            raise RuntimeError("Watchtower rollback unverified")
        print("task_status_https_watchtower=disabled", flush=True)
    elif phase == "verify-task-status":
        require_task_provider()
        check_task_service("node", runtime, True)
        receipt = remote_task("watchtower-verify-task-status", runtime).strip()
        if re.fullmatch(rb"task_status_https_returned=[1-9][0-9]{0,2}", receipt) is None:
            raise RuntimeError("no verified HTTPS task read")
        print(receipt.decode("ascii"), flush=True)


# Fixed owner-operated pilot. Never reuse the task status drop-in or permissions.
SCHEDULE_FLAG = b"GWAY_AGENTOPS_STATUS_SCHEDULED_GET=1"
SCHEDULE_CONTENT = b"[Service]\nEnvironment=" + SCHEDULE_FLAG + b"\n"
SCHEDULE_RUNTIME = "5a6b012553270cab91e647aa89df06188b010ed8"


def schedule_drop(role):
    return UNITS / (task_service(role) + ".d") / "99-agentops-scheduled-get.conf"


def require_schedule_runtime(role, runtime):
    if runtime != SCHEDULE_RUNTIME:
        raise ValueError("unexpected scheduled_get rollout revision")
    verify_runtime(role, runtime)
    if role == "node":
        require_task_provider()


def require_schedule_drop(path):
    meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(path))
    if meta.strip() != b"regular file:0:root:644" or admin("/usr/bin/cat", "--", str(path)) != SCHEDULE_CONTENT:
        raise PermissionError("unreviewed scheduled_get drop-in")


def schedule_ready(role, enabled, previous=None):
    service = task_service(role)
    for _ in range(20):
        process = task_process(service)
        if (process and (previous is None or process[0] != previous[0])
                and all(service_flag(service, flag, process[1]) for flag in (V2_FLAG, V3_FLAG, TASK_FLAG))
                and service_flag(service, SCHEDULE_FLAG, process[1]) == enabled
                and (role == "node" or task_http_ready())
                and task_process(service) == process):
            return process
        time.sleep(0.5)
    raise RuntimeError("scheduled_get service not ready")


def schedule_preflight(role, runtime):
    require_schedule_runtime(role, runtime)
    schedule_ready(role, False)
    path = schedule_drop(role)
    staged = path.with_suffix(".next")
    require_absent(path)
    require_absent(staged)
    service = task_service(role)
    pid = task_process(service)[1].decode("ascii")
    with tempfile.TemporaryDirectory(prefix="gway-scheduled-pilot-") as tmp:
        local = put(Path(tmp), path.name, SCHEDULE_CONTENT)
        for args in (("/usr/bin/install", "-o", "root", "-g", "root", "-m", "0644", str(local), str(staged)),
                     ("/usr/bin/mv", "-T", "--", str(staged), str(path)),
                     ("/usr/bin/rm", "--", str(path)),
                     ("/usr/bin/rm", "--", str(staged)),
                     ("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(staged)),
                     ("/usr/bin/cat", "--", str(staged)),
                     ("/usr/bin/cat", "--", str(path)),
                     ("/usr/bin/grep", "-zFxq", SCHEDULE_FLAG.decode("ascii"), f"/proc/{pid}/environ"),
                     ("/usr/bin/systemctl", "daemon-reload"),
                     ("/usr/bin/systemctl", "restart", service)):
            run("/usr/bin/sudo", "-n", "-l", "--", *args)
    if role == "watchtower":
        run("/usr/bin/sudo", "-n", "-l", "--", "/usr/bin/journalctl", "--no-pager", "-o", "cat",
            "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
    print(f"scheduled_get_preflight_{role}=ok", flush=True)


def schedule_apply(role, runtime, enable):
    require_schedule_runtime(role, runtime)
    service = task_service(role)
    path = schedule_drop(role)
    staged = path.with_suffix(".next")
    previous = task_process(service)
    installed_here = False
    try:
        if enable:
            require_absent(path)
            require_absent(staged)
            try:
                with tempfile.TemporaryDirectory(prefix="gway-scheduled-pilot-") as tmp:
                    local = put(Path(tmp), path.name, SCHEDULE_CONTENT)
                    install_file(local, staged, "root", "0644")
                require_schedule_drop(staged)
                admin("/usr/bin/mv", "-T", "--", str(staged), str(path))
                installed_here = True
            finally:
                if staged.exists() or staged.is_symlink():
                    require_schedule_drop(staged)
                    admin("/usr/bin/rm", "--", str(staged))
        elif path.exists() or path.is_symlink():
            require_schedule_drop(path)
            admin("/usr/bin/rm", "--", str(path))
        else:
            schedule_ready(role, False)
            print(f"scheduled_get_{role}=disabled", flush=True)
            return
        systemctl("daemon-reload")
        systemctl("restart", service)
        schedule_ready(role, enable, previous=previous)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if installed_here:
            try:
                schedule_apply(role, runtime, False)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                print(f"scheduled_get_rollback_failed_{role}=yes", file=sys.stderr, flush=True)
        raise
    action = "enabled" if enable else "disabled"
    print(f"scheduled_get_{role}={action}", flush=True)


def schedule_phase(phase, runtime):
    role = "watchtower" if phase.startswith("watchtower-") else "node"
    action = phase.removeprefix("watchtower-")
    if action == "preflight-scheduled-get":
        schedule_preflight(role, runtime)
        if role == "node":
            if remote("watchtower-preflight-scheduled-get", runtime=runtime).strip() != b"scheduled_get_preflight_watchtower=ok":
                raise RuntimeError("Watchtower preflight lacked a receipt")
            print("scheduled_get_preflight_watchtower=ok", flush=True)
    elif action == "enable-scheduled-get":
        if role == "watchtower":
            schedule_preflight(role, runtime)
            schedule_apply(role, runtime, True)
            return
        schedule_preflight(role, runtime)
        try:
            reply = remote("watchtower-enable-scheduled-get", runtime=runtime).splitlines()
            if reply != [b"scheduled_get_preflight_watchtower=ok", b"scheduled_get_watchtower=enabled"]:
                raise RuntimeError("Watchtower enable lacked a receipt")
            schedule_apply(role, runtime, True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            # Includes transport loss after a possible successful remote restart.
            try:
                remote("watchtower-rollback-scheduled-get", runtime=runtime)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                print("scheduled_get_rollback_failed_watchtower=yes", file=sys.stderr, flush=True)
            raise
        print("scheduled_get_watchtower=enabled", flush=True)
    elif action == "rollback-scheduled-get":
        if role == "watchtower":
            schedule_apply(role, runtime, False)
            return
        try:
            schedule_apply(role, runtime, False)
        finally:
            if remote("watchtower-rollback-scheduled-get", runtime=runtime).strip() != b"scheduled_get_watchtower=disabled":
                raise RuntimeError("Watchtower rollback lacked a receipt")
            print("scheduled_get_watchtower=disabled", flush=True)
    elif action == "verify-scheduled-get":
        require_schedule_runtime(role, runtime)
        schedule_ready(role, True)
        if role == "watchtower":
            journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                            "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
            timings = [match[1] for line in journal.splitlines()
                       if (match := re.fullmatch(rb"gway_outbound_read operation=agentops_scheduled_get "
                                                rb"outcome=returned elapsed_ms=([0-9]{1,5})", line))]
            print("scheduled_get_https_ms=" + ",".join(value.decode("ascii") for value in timings[-10:]), flush=True)
        else:
            receipt = remote("watchtower-verify-scheduled-get", runtime=runtime).strip()
            if re.fullmatch(rb"scheduled_get_https_ms=[0-9]{1,5}(?:,[0-9]{1,5}){0,9}", receipt) is None:
                raise RuntimeError("no recent scheduled_get HTTPS receipt")
            print(receipt.decode("ascii"), flush=True)


# Fixed rollout profiles; no caller-supplied flags, filenames, or services.
NEXT_PROVIDER = "3d946776837f72ed56802826844adfaae45412ad"
TASK_LIST_PROVIDER = "56417cec1c444af477db9bc1b2547cdedd6cca88"
LEDGER_PAGES_PROVIDER = "ca870b64781102f4b9f027690bdae0bf119bc982"
# Reviewed gway-repo main with the timeline page bound from gway-repo#23.
REPO_PRS_PROVIDER_SHA = "ccbc9ef7f95b2c1f0177f5175f1cbefc0d72e820"
NEXT_ROUTES = {
    "daily-health-status": ("agentops_daily_health_status", b"GWAY_AGENTOPS_STATUS_DAILY_HEALTH=1", b"read"),
    "observe-summary": ("agentops_observe_summary", b"GWAY_AGENTOPS_STATUS_OBSERVE_SUMMARY=1", b"read"),
    "github-workflow-list": ("github_workflow_list", b"GWAY_REPO_HTTPS_WORKFLOW_LIST=1", b"read"),
    "github-pr": ("github_pr", b"GWAY_REPO_HTTPS_PR=1", b"read"),
    "github-issue": ("github_issue", b"GWAY_REPO_HTTPS_ISSUE=1", b"read"),
    "github-issue-prs": ("github_issue_prs", b"GWAY_REPO_HTTPS_PRS=1", b"read"),
    "github-workflow-health": ("github_workflow_health", b"GWAY_REPO_HTTPS_WORKFLOW_HEALTH=1", b"read"),
    "github-review-summary": ("github_review_summary", b"GWAY_REPO_HTTPS_REVIEW_SUMMARY=1", b"read"),
    "scheduled-list": ("agentops_scheduled_list", b"GWAY_AGENTOPS_STATUS_SCHEDULED_LIST=1", b"read"),
    "recurring-list": ("agentops_recurring_list", b"GWAY_AGENTOPS_STATUS_RECURRING_LIST=1", b"read"),
    "task-list": ("agentops_task_list", b"GWAY_AGENTOPS_STATUS_TASK_LIST=1", b"read"),
    "workspace-session-status": ("agentops_workspace_session_status", b"GWAY_AGENTOPS_STATUS_WORKSPACE_SESSION=1", b"read"),
    "recurring-get": ("agentops_recurring_get", b"GWAY_AGENTOPS_STATUS_RECURRING_GET=1", b"read"),
    "task-cancel": ("agentops_task_cancel", b"GWAY_AGENTOPS_STATUS_TASK_CANCEL=1", b"execute"),
    "github-commit-checks": ("github_commit_checks", b"GWAY_REPO_HTTPS_COMMIT_CHECKS=1", b"read"),
    "github-workflow-runs": ("github_workflow_runs", b"GWAY_REPO_HTTPS_WORKFLOW_RUNS=1", b"read"),
    "github-context-checks": ("github_context_checks", b"GWAY_REPO_HTTPS_CONTEXT_CHECKS=1", b"read"),
    "github-branch-rules": ("github_branch_effective_rules", b"GWAY_REPO_HTTPS_BRANCH_RULES=1", b"read"),
}
NEXT_ROUTE_PHASES = frozenset(
    f"{action}-{name}" for action in ("preflight", "enable", "verify", "rollback") for name in NEXT_ROUTES
)


def next_route_spec(role, name):
    operation, flag, scope = NEXT_ROUTES[name]
    service = task_service(role)
    path = UNITS / (service + ".d") / f"99-agentops-{name}.conf"
    return operation, flag, scope, service, path, b"[Service]\nEnvironment=" + flag + b"\n"


def next_route_ready(role, name, expected, previous=None):
    _, flag, _, service, _, _ = next_route_spec(role, name)
    for _ in range(20):
        process = task_process(service)
        if (process and (previous is None or process[0] != previous[0])
                and all(service_flag(service, key, process[1])
                        for key in (V2_FLAG, V3_FLAG, TASK_FLAG, SCHEDULE_FLAG))
                and service_flag(service, flag, process[1]) == expected
                and (role == "node" or task_http_ready())
                and task_process(service) == process):
            return process
        time.sleep(0.5)
    raise RuntimeError("HTTPS route flags or service readiness did not match")


def next_route_preflight(role, name):
    _, flag, _, service, path, content = next_route_spec(role, name)
    stage = path.with_suffix(".next")
    require_absent(path)
    require_absent(stage)
    pid = task_process(service)[1].decode("ascii")
    with tempfile.TemporaryDirectory(prefix="gway-typed-route-") as tmp:
        local = put(Path(tmp), path.name, content)
        args = [
            ("/usr/bin/install", "-o", "root", "-g", "root", "-m", "0644", str(local), str(stage)),
            ("/usr/bin/mv", "-T", "--", str(stage), str(path)),
            ("/usr/bin/grep", "-zFxq", flag.decode("ascii"), f"/proc/{pid}/environ"),
            ("/usr/bin/systemctl", "daemon-reload"),
            ("/usr/bin/systemctl", "restart", service),
        ]
        for file in (path, stage):
            args.extend([("/usr/bin/rm", "--", str(file)), ("/usr/bin/cat", "--", str(file)),
                         ("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(file))])
        if role == "watchtower":
            args.append(("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                         "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600"))
        for argv in args:
            run("/usr/bin/sudo", "-n", "-l", "--", *argv)
    next_route_ready(role, name, False)


def next_route_apply(role, name, enabled):
    _, _, _, service, path, content = next_route_spec(role, name)
    stage = path.with_suffix(".next")
    previous = task_process(service)

    def check_file(file):
        meta = admin("/usr/bin/stat", "--format=%F:%u:%G:%a", "--", str(file))
        if meta.strip() != b"regular file:0:root:644" or admin("/usr/bin/cat", "--", str(file)) != content:
            raise PermissionError("unexpected HTTPS route configuration")

    published = False
    try:
        if enabled:
            require_absent(path)
            require_absent(stage)
            try:
                with tempfile.TemporaryDirectory(prefix="gway-typed-route-") as tmp:
                    local = put(Path(tmp), path.name, content)
                    install_file(local, stage, "root", "0644")
                check_file(stage)
                admin("/usr/bin/mv", "-T", "--", str(stage), str(path))
                published = True
            finally:
                if stage.exists() or stage.is_symlink():
                    check_file(stage)
                    admin("/usr/bin/rm", "--", str(stage))
        elif path.exists() or path.is_symlink():
            check_file(path)
            admin("/usr/bin/rm", "--", str(path))
        else:
            # A previous rollback may have removed the file before its restart
            # failed. Reconcile that case instead of treating absence as success.
            try:
                next_route_ready(role, name, False)
                return
            except RuntimeError:
                pass
        systemctl("daemon-reload")
        systemctl("restart", service)
        next_route_ready(role, name, enabled, previous=previous)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if published:
            try:
                next_route_apply(role, name, False)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                print(f"typed_route_local_rollback_failed={role}:{name}", file=sys.stderr, flush=True)
        raise


def require_observe_summary_provider():
    manifest = Path("/etc/gway-mcp-providers/agentops.json")
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeError("untrusted AgentOps provider declaration")
    declaration = json.loads(manifest.read_bytes())
    active = Path.home() / ".local/share/gway-agent-ops/current/bin/agent-mcp"
    revision = declaration.get("revision")
    if (declaration.get("source_id") != "agentops"
            or declaration.get("executable") != str(active)
            or declaration.get("argv") != [str(active)]
            or type(revision) is not str or re.fullmatch(r"[0-9a-f]{40}", revision) is None):
        raise RuntimeError("unexpected AgentOps provider declaration")
    require_task_provider(revision)
    reply = run(str(active), data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', limit=8)
    if len(reply) > 65536:
        raise RuntimeError("oversized AgentOps tool catalog")
    tools = json.loads(reply)["result"]["tools"]
    selected = [tool for tool in tools if tool.get("name") == "observe"]
    if len(selected) != 1 or not advertises_observe_summary(selected[0]):
        raise RuntimeError("AgentOps observe summary is not installed")


def advertises_observe_summary(tool):
    return (tool.get("annotations", {}).get("readOnlyHint") is True
            and tool.get("inputSchema", {}).get("properties", {}).get("summary_only", {}).get("type") == "boolean")


def require_repo_prs_provider():
    manifest = Path("/etc/gway-mcp-providers/repo.json")
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 8192:
        raise RuntimeError("untrusted repo provider declaration")
    declaration = json.loads(manifest.read_bytes())
    executable = (Path.home() / ".local/share/gway-repo/releases" /
                  REPO_PRS_PROVIDER_SHA / "bin/gway-repo-mcp")
    if (type(declaration) is not dict or declaration.get("source_id") != "repo"
            or declaration.get("revision") != REPO_PRS_PROVIDER_SHA
            or declaration.get("executable") != str(executable)
            or declaration.get("argv") != [str(executable)]
            or not executable.is_file()):
        raise RuntimeError("repo provider does not match the reviewed linked-PR release")
    reply = run(str(executable), data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', limit=8)
    if len(reply) > 65536:
        raise RuntimeError("oversized repo tool catalog")
    tools = json.loads(reply)["result"]["tools"]
    selected = [tool for tool in tools if tool.get("name") == "prs"]
    if len(selected) != 1 or selected[0].get("annotations", {}).get("readOnlyHint") is not True:
        raise RuntimeError("read-only repo prs is not installed")
    properties = selected[0].get("inputSchema", {}).get("properties", {})
    if (properties.get("repository", {}).get("type") != "string"
            or properties.get("number", {}).get("type") != "integer"):
        raise RuntimeError("repo prs argument contract does not match")


def next_route_phase(phase, runtime):
    if re.fullmatch(r"[0-9a-f]{40}", runtime) is None:
        raise ValueError("invalid typed-route runtime")
    nested = phase.startswith("watchtower-")
    phase = phase.removeprefix("watchtower-")
    if phase not in NEXT_ROUTE_PHASES:
        raise ValueError("unknown typed-route phase")
    action, name = phase.split("-", 1)
    role = "watchtower" if nested else "node"
    verify_runtime(role, runtime)
    if not nested and name == "observe-summary" and action != "rollback":
        require_observe_summary_provider()
    elif not nested and name == "github-issue-prs" and action != "rollback":
        require_repo_prs_provider()
    elif not nested and not name.startswith("github-") and action != "rollback":
        provider = {
            "task-list": TASK_LIST_PROVIDER,
            "scheduled-list": LEDGER_PAGES_PROVIDER,
            "daily-health-status": LEDGER_PAGES_PROVIDER,
            "recurring-list": LEDGER_PAGES_PROVIDER,
        }.get(name, NEXT_PROVIDER)
        require_task_provider(provider)
    receipt = f"typed_route_{action}=" + name
    remote_phase = "watchtower-" + phase

    def peer(expected):
        if remote(remote_phase, runtime=runtime).strip() != expected.encode("ascii"):
            raise RuntimeError("Watchtower typed-route proof did not match")

    if action == "preflight":
        next_route_preflight(role, name)
        if not nested:
            peer(receipt)
    elif action == "enable":
        next_route_preflight(role, name)
        if nested:
            next_route_apply(role, name, True)
        else:
            # Both peers must pass sudo and service preflight before either changes.
            if remote("watchtower-preflight-" + name, runtime=runtime).strip() != (
                    "typed_route_preflight=" + name).encode("ascii"):
                raise RuntimeError("Watchtower typed-route preflight did not match")
            try:
                peer(receipt)
                next_route_apply(role, name, True)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                try:
                    reply = remote("watchtower-rollback-" + name, runtime=runtime).strip()
                    if reply != ("typed_route_rollback=" + name).encode("ascii"):
                        raise RuntimeError("Watchtower rollback unverified")
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    print(f"typed_route_peer_rollback_failed={name}", file=sys.stderr, flush=True)
                raise
    elif action == "rollback":
        try:
            next_route_apply(role, name, False)
        finally:
            if not nested:
                peer(receipt)
    else:
        next_route_ready(role, name, True)
        if nested:
            operation, _, scope, _, _, _ = next_route_spec(role, name)
            journal = admin("/usr/bin/journalctl", "--no-pager", "-o", "cat",
                            "-u", GATEWAY, "--since", "5 minutes ago", "-n", "600")
            pattern = rb"gway_outbound_" + scope + rb" operation=" + operation.encode("ascii")
            timings = [m[1] for line in journal.splitlines()
                       if (m := re.fullmatch(pattern + rb" outcome=returned elapsed_ms=([0-9]{1,5})", line))]
            if not timings:
                raise RuntimeError("no recent typed-route HTTPS call receipt")
            print(receipt + ":" + ",".join(n.decode("ascii") for n in timings[-10:]), flush=True)
            return
        proof = remote(remote_phase, runtime=runtime).strip()
        if re.fullmatch(receipt.encode("ascii") + rb":[0-9]{1,5}(?:,[0-9]{1,5}){0,9}", proof) is None:
            raise RuntimeError("no recent typed-route HTTPS call receipt")
        print(proof.decode("ascii"), flush=True)
        return
    print(receipt, flush=True)


def main():
    phase, runtime = sys.argv[1:]
    if phase.removeprefix("watchtower-") in NEXT_ROUTE_PHASES:
        try:
            next_route_phase(phase, runtime)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise RuntimeError(f"typed-route phase failed: {phase}") from None
        return
    if phase.removeprefix("watchtower-") in (
            "preflight-scheduled-get", "enable-scheduled-get",
            "verify-scheduled-get", "rollback-scheduled-get"):
        if runtime != SCHEDULE_RUNTIME:
            raise ValueError("unexpected scheduled_get runtime")
        try:
            schedule_phase(phase, runtime)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise RuntimeError(f"scheduled_get pilot phase failed: {phase}") from None
        return
    task_phases = ("enable-task-status", "rollback-task-status", "verify-task-status",
                   "inspect-task-status", "watchtower-inspect-task-status",
                   "inspect-task-startup", "watchtower-task-startup-evidence",
                   "watchtower-enable-task-status", "watchtower-rollback-task-status",
                   "watchtower-verify-task-status", "verify-task-status-current",
                   "watchtower-verify-task-status-current", "trace-task-status",
                   "watchtower-trace-task-status")
    if phase in task_phases:
        if re.fullmatch(r"[0-9a-f]{40}", runtime) is None:
            raise ValueError("unreviewed task status runtime")
        task_status_phase(phase, runtime)
        return
    v2_current = ("restart-v2", "verify-v2", "watchtower-verify-v2")
    v3_stage = ("stage-v3", "watchtower-stage-v3")
    v3_current = ("restart-v3", "verify-v3", "rollback-v3", "watchtower-ready-v3",
                  "watchtower-verify-v3", "watchtower-rollback-v3")
    if (not re.fullmatch(r"[0-9a-f]{40}", runtime)
            or (phase in v3_stage and runtime != V3_STAGE_RUNTIME)
            or (phase not in (*v2_current, *v3_current, *v3_stage) and runtime != RUNTIME)):
        raise ValueError("unreviewed runtime")
    if phase == "watchtower-stage-v3":
        stage_v3("watchtower", runtime)
    elif phase == "stage-v3":
        verify_runtime("node", runtime)
        if b"cutover_v3_staged=watchtower" not in remote("watchtower-stage-v3", runtime=runtime).splitlines():
            raise RuntimeError("no Watchtower staging receipt")
        stage_v3("node", runtime)
    elif phase == "watchtower-ready-v3":
        watchtower_ready_v3(runtime)
    elif phase == "restart-v3":
        restart_v3(runtime)
    elif phase == "watchtower-verify-v3":
        verify_v3(runtime)
    elif phase == "verify-v3":
        verify_runtime("node", runtime)
        out = remote("watchtower-verify-v3", runtime=runtime)
        lines = [line for line in out.splitlines()
                 if re.fullmatch(rb"cutover_v3_assignments_verified=[1-9][0-9]{0,2}", line)]
        if len(lines) != 1:
            raise RuntimeError("missing unique HTTPS assignment evidence")
        print(lines[0].decode(), flush=True)
    elif phase == "watchtower-rollback-v3":
        rollback_v3("watchtower", runtime)
    elif phase == "rollback-v3":
        rollback_v3("node", runtime)
        if b"cutover_v3_rolled_back=watchtower" not in remote("watchtower-rollback-v3", runtime=runtime).splitlines():
            raise RuntimeError("no Watchtower rollback receipt")
    elif phase in ("watchtower", "activate"):
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="gway-https-status-") as directory:
            if phase == "watchtower":
                watchtower(SPEC, Path(directory))
            else:
                activate_node(Path(directory))
    elif phase == "watchtower-evidence":
        watchtower_evidence()
    elif phase == "watchtower-stage-v2":
        stage_v2("watchtower")
    elif phase == "stage-v2":
        verify_runtime("node")
        if b"cutover_v2_staged=watchtower" not in remote("watchtower-stage-v2").splitlines():
            raise RuntimeError("no Watchtower staging receipt")
        stage_v2("node")
    elif phase == "restart-v2":
        verify_runtime("node", runtime)
        _, _, raw = read_v2_config("node")
        if V2_FLAG not in raw.splitlines() or v2_environment(raw, "node") != raw:
            raise ValueError("expected staged v2 flag")
        systemctl("is-enabled", "--quiet", WORKER)
        systemctl("restart", WORKER)
        systemctl("is-active", "--quiet", WORKER)
        print("cutover_v2_worker=restarted", flush=True)
    elif phase == "watchtower-verify-v2":
        verify_v2(runtime)
    elif phase == "verify-v2":
        verify_runtime("node", runtime)
        out = remote("watchtower-verify-v2", runtime=runtime)
        prefix = b"cutover_v2_evidence="
        only, = [line[len(prefix):] for line in out.splitlines() if line.startswith(prefix)]
        counts = json.loads(only)
        if (set(counts) != {"android_status", "github_workflow_status"}
                or any(type(value) is not int or not 1 <= value <= 600 for value in counts.values())):
            raise RuntimeError("both HTTPS reads not verified")
        print("cutover_v2_evidence=" + json.dumps(counts, sort_keys=True), flush=True)
    elif phase == "verify-enable":
        verify_runtime("node")
        systemctl("is-active", "--quiet", WORKER)
        if b"cutover_https_return=verified" not in remote("watchtower-evidence").splitlines():
            raise RuntimeError("HTTPS delivery not verified")
        systemctl("enable", WORKER)
        print("cutover_worker=enabled", flush=True)
    elif phase == "start-worker":
        verify_runtime("node")
        systemctl("start", WORKER)
        systemctl("is-active", "--quiet", WORKER)
        print("cutover_worker=started_not_enabled", flush=True)
    elif phase == "stop-worker":
        verify_runtime("node")
        systemctl("disable", "--now", WORKER)
        print("cutover_worker=stopped", flush=True)
    else:
        raise ValueError("unreviewed phase")


if __name__ == "__main__":
    try:
        main()
    except TaskCutoverError as exc:
        print(exc.receipt, file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        # Never forward raw exception text or any stdout containing certificates.
        print(f"cutover_result=failed:{type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
