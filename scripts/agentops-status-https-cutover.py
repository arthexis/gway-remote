#!/usr/bin/env python3
"""Owner-dispatched rollout for exactly AgentOps status from gway-001."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import ssl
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


def verify_runtime(role):
    if pwd.getpwuid(os.geteuid()).pw_name != ROLE[role] or os.geteuid() == 0:
        raise PermissionError("wrong operator account")
    if (run("/bin/hostname", "-s").decode().strip() == NODE) != (role == "node"):
        raise PermissionError("wrong host")
    if os.readlink(STAGED) != "releases/" + RUNTIME:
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


def remote(phase, spec=None):
    if phase not in ("watchtower", "watchtower-evidence"):
        raise ValueError("unreviewed Watchtower operation")
    # Fixed operator workflow, strict known_hosts, no credential in arguments.
    script = "SPEC = " + repr(spec) + "\n" + Path(__file__).read_text()
    command = 'test "$(id -un)" = ubuntu && /usr/bin/python3 -I - ' + phase + " " + RUNTIME
    return run(*SSH, command, data=script.encode(), limit=55)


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


def main():
    phase, runtime = sys.argv[1:]
    if runtime != RUNTIME:
        raise ValueError("unreviewed runtime")
    if phase in ("watchtower", "activate"):
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="gway-https-status-") as directory:
            if phase == "watchtower":
                watchtower(SPEC, Path(directory))
            else:
                activate_node(Path(directory))
    elif phase == "watchtower-evidence":
        watchtower_evidence()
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
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        # Never forward raw exception text or any stdout containing certificates.
        print(f"cutover_result=failed:{type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
