"""Foreground per-user node. Only local console arguments select authority."""
import argparse
import getpass
import hashlib
import subprocess
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from . import wireguard_satellite as satellite
from .wireguard_enrollment_contract import validate_enrollment
from .node_exec_contract import validate_request_id
from .mcp_node_providers import dispatch_node_provider_request, NodeProviderError
from .mcp_source_registry import SourceRegistration


def save(path, value):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / path.name
        candidate.write_text(json.dumps(value), encoding="utf8")
        os.replace(candidate, path)


def register(path, device, public_key, token, server_key):
    request = dict(device=device, public_key=public_key, token=token)
    validate_enrollment(request)
    identity = dict(device=device, public_key=public_key, server_public_key=satellite._key(server_key))
    if path.exists():
        state = json.loads(path.read_bytes())
        if any(state[k] != v for k, v in identity.items()):
            raise ValueError("identity mismatch")
        if state.get("registered"):
            return state
    save(path, identity)
    reply = satellite._enroll(satellite.DEFAULT_URL, device, public_key, token)
    address, endpoint, gateway = satellite._validate(reply, device, public_key, server_key)
    state = dict(identity, registered=True, address=address,
                 server_endpoint=endpoint, server_tunnel_ip=gateway)
    save(path, state)
    return state


def handshake(server_key):
    """Observe only the existing tunnel. Never start services or change peers."""
    if os.name != "nt":
        return "unavailable"
    binary = Path(os.environ["ProgramFiles"]) / "WireGuard" / "wg.exe"
    if not binary.is_file():
        return "unavailable"
    result = subprocess.run(
        [binary, "show", "gway", "latest-handshakes"], check=True,
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE,
        env={"SystemRoot": os.environ["SystemRoot"]}, timeout=5, text=True)
    for line in result.stdout.splitlines():
        peer, timestamp = line.split()
        if peer == server_key:
            return "recent" if 0 <= time.time() - int(timestamp) <= 180 else "stale"
    return "unknown"


def monitor(server_key):
    delay = 1
    while True:
        try:
            status = handshake(server_key)
        except (OSError, subprocess.SubprocessError, ValueError):
            status = "unknown"
        print(json.dumps(dict(wireguard_handshake=status)), flush=True)
        online = status == "recent"
        time.sleep(60 if online else delay)
        delay = 1 if online else min(60, delay * 2)


def registrations(root):
    root = root.resolve()
    policy = root / "tabletop.json"
    if not policy.exists():
        return ()
    if policy.stat().st_size > 4096 or policy.resolve() != policy:
        raise ValueError("unsafe provider manifest")
    config = json.loads(policy.read_bytes())
    if (type(config) is not dict or set(config) != {"revision", "sha256"}
            or type(config["sha256"]) is not str):
        raise ValueError("invalid provider manifest")
    package = root / "tabletop.pyz"
    if package.resolve() != package or not package.is_file():
        raise ValueError("unsafe provider package")
    with package.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != config["sha256"]:
            raise ValueError("provider changed")
    interpreter = os.path.abspath(sys.executable)
    registration = SourceRegistration(
        "tabletop", config["revision"], interpreter,
        (interpreter, "-I", "-S", str(package)), "current_user", enabled=True)
    return (registration,)


def dispatch(root, node, payload, *, execute=False):
    if type(payload) is not dict or payload.get("node") != node:
        raise ValueError("wrong destination")
    rid = validate_request_id(payload["request_id"])
    request = {k: v for k, v in payload.items() if k not in ("node", "request_id")}
    op = request["operation"]
    if op == "provider_read":
        request["operation"] = "provider_call"
    elif op not in ("provider_list", "provider_select") and not (execute and op == "provider_call"):
        raise PermissionError("unsupported operation")
    result = dispatch_node_provider_request(
        registrations(root), request, node_id=node,
        trusted_scope="execute" if op == "provider_call" else "read")
    return dict(node=node, request_id=rid, result=result)


def run(root):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    enroll = commands.add_parser("register")
    enroll.add_argument("device")
    enroll.add_argument("public_key")
    enroll.add_argument("server_key")
    commands.add_parser("status")
    commands.add_parser("monitor")
    commands.add_parser("receive")
    serve = commands.add_parser("serve")
    serve.add_argument("--execute", action="store_true")
    rpc = commands.add_parser("rpc")
    rpc.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if os.name == "nt" and args.command in ("register", "rpc", "serve", "receive"):
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            raise PermissionError("non-elevated session required")
    path = root / "identity.json"
    if args.command == "register":
        if not sys.stdin.isatty():
            raise PermissionError("console required")
        return register(path, args.device, args.public_key, getpass.getpass("Invitation: "), args.server_key)
    state = json.loads(path.read_bytes()) if path.exists() else {}
    if args.command == "status":
        return dict(platform=sys.platform, device=state.get("device"),
                    registered=state.get("registered", False),
                    tabletop_configured=(root / "tabletop.json").is_file(),
                    provider_transport="manual_ssh_desktop",
                    unavailable=["shell", "systemd", "deployment", "file_upload",
                                 "managed_wireguard", "linux_metrics"])
    if state.get("registered") is not True:
        raise PermissionError("not registered")
    if args.command == "monitor":
        return monitor(state["server_public_key"])
    if args.command in ("serve", "receive"):
        from .native_receiver import entry
        return entry(root, state, args)
    raw = sys.stdin.buffer.readline(65537)
    if len(raw) > 65536:
        raise ValueError("oversize request")
    return dispatch(root, state["device"], json.loads(raw), execute=args.execute)


def main():
    try:
        result = run(Path(sys.argv[0]).resolve().parent)
        print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except NodeProviderError as exc:
        raise SystemExit(json.dumps({"error": exc.code}))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, EOFError):
        raise SystemExit('{"error":"node_request_failed"}')
