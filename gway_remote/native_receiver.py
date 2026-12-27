"""One pinned SSH provider request, delivered to the current desktop user.

OpenSSH authenticates the dedicated forced-command key. The local directory is
inside the installer's protected user DACL. No network server, queue recovery,
credential file, shell or alternate source of scope is introduced here.
"""
from contextvars import ContextVar
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time

from .mcp_provider_delivery import MAX_REPLY_BYTES
from .node_exec_contract import validate_request_id

active_request = ContextVar("native_request_cancelled", default=lambda: False)
LIFETIME = 11
BASE = {"node", "operation", "request_id"}
CALL = BASE | {"provider", "tool", "arguments"}


def validate_route(request, node):
    if type(request) is not dict or request.get("node") != node:
        raise PermissionError("invalid destination")
    validate_request_id(request.get("request_id"))
    op = request.get("operation")
    if op == "provider_list" and set(request) == BASE:
        return
    if op == "provider_select" and set(request) == BASE | {"providers"}:
        # Alias resolution may supply more than one candidate. The node
        # registry still contains only its reviewed local provider.
        from .mcp_provider_selection import validate_selection
        validate_selection(request["providers"])
        return
    if (op in ("provider_read", "provider_call") and set(request) == CALL
            and request["provider"] == "tabletop" and type(request["arguments"]) is dict
            and type(request["tool"]) is str and re.fullmatch("[a-z][a-z0-9_]{0,63}", request["tool"])):
        return
    raise PermissionError("unsupported Windows request")


def check_peer(state, env):
    # These are sshd-supplied routing checks. They are never a substitute for
    # the operator-installed forced-command restriction on the Watchtower key.
    parts = env.get("SSH_CONNECTION", "").split()
    if (env.get("SSH_ORIGINAL_COMMAND") != "gway-exec-protocol-v1" or len(parts) != 4
            or "SSH_TTY" in env or parts[0] != state["server_tunnel_ip"]
            or parts[2] != str(ipaddress.ip_interface(state["address"]).ip)):
        raise PermissionError("wrong transport")


def load(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("message too large")
    return json.loads(raw)


def write(path, value, limit):
    raw = json.dumps(value, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(raw) >= limit:
        raise ValueError("message too large")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(raw)
    os.replace(file.name, path)


def current(root):
    channel = load(root / "desktop.json", 256)
    if type(channel) is not str or not re.fullmatch("desktop-[a-f0-9]{32}", channel):
        raise PermissionError("invalid desktop")
    path = root / channel
    if path.resolve() != path or not (path / "active").is_file():
        raise PermissionError("desktop unavailable")
    return path


def forward(root, node, raw):
    """The SSH process owns transient files and removes them on return."""
    root = root.resolve()
    if len(raw) > 65536:
        raise ValueError("oversize request")
    request = json.loads(raw)
    validate_route(request, node)
    deadline = time.monotonic() + LIFETIME
    channel = current(root)
    with tempfile.TemporaryDirectory(prefix="rpc-", dir=channel) as tmp:
        slot = Path(tmp)
        write(slot / "request", [deadline, request], 400000)
        while time.monotonic() < deadline:
            if (slot / "reply").exists():
                reply = load(slot / "reply", MAX_REPLY_BYTES)
                if (type(reply) is not dict or reply.get("node") != node
                        or reply.get("request_id") != request["request_id"]
                        or set(reply) != {"node", "request_id", "result"}):
                    raise PermissionError("unconfirmed result")
                return reply
            if not (channel / "active").is_file():
                break
            time.sleep(.04)
    raise TimeoutError("delivery uncertain")


class Desktop:
    def __init__(self, root, node, execute):
        self.root, self.node, self.execute = root.resolve(), node, execute
        self.seen = set()
        self.channel = self.root / ("desktop-" + secrets.token_hex(16))

    def __enter__(self):
        self.channel.mkdir(mode=0o700)
        (self.channel / "active").touch(exist_ok=False)
        write(self.root / "desktop.json", self.channel.name, 256)
        return self

    def __exit__(self, *_):
        # Never delete a newer session or replay files left by a crash.
        try:
            (self.channel / "active").unlink(missing_ok=True)
            self.channel.rmdir()
        except OSError:
            pass

    def step(self):
        from .native_node import dispatch
        if current(self.root) != self.channel:
            raise PermissionError("desktop superseded")
        for slot in self.channel.glob("rpc-*"):
            if not (slot / "request").exists() or slot.resolve() != slot:
                continue
            try:
                (slot / "request").rename(slot / "claimed")
                deadline, request = load(slot / "claimed", 400000)
                validate_route(request, self.node)
                rid = request["request_id"]

                def cancelled():
                    return (not 0 < deadline - time.monotonic() <= LIFETIME
                            or not (slot / "claimed").exists()
                            or current(self.root) != self.channel)

                if cancelled() or rid in self.seen:
                    raise PermissionError("stale or repeated request")
                if request["operation"] == "provider_call":
                    if not self.execute or len(self.seen) >= 65536:
                        raise PermissionError("execution unavailable")
                    self.seen.add(rid)
                token = active_request.set(cancelled)
                try:
                    reply = dispatch(self.root, self.node, request, execute=self.execute)
                finally:
                    active_request.reset(token)
                if not cancelled():
                    write(slot / "reply", reply, MAX_REPLY_BYTES)
            except (ValueError, OSError, KeyError, TypeError, RuntimeError):
                if slot.is_dir():
                    try:
                        write(slot / "reply", {"error": "unconfirmed"}, MAX_REPLY_BYTES)
                    except OSError:
                        pass


def read_request():
    # Closing a client that never finishes stdin must not strand a receiver.
    import queue
    import threading
    data = queue.Queue()

    def read():
        try:
            body = bytearray()
            while len(body) <= 65536:
                chunk = os.read(sys.stdin.fileno(), 65537 - len(body))
                if not chunk:
                    break
                body.extend(chunk)
            data.put(bytes(body))
        except OSError:
            data.put(b"")

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    try:
        return data.get(timeout=3)
    except queue.Empty:
        raise TimeoutError("incomplete SSH request") from None


def check_private_root(root):
    """Recheck the installer ACL before accepting local handoffs."""
    if root.resolve() != root.parent.resolve() / root.name:
        raise PermissionError("redirected installation")
    if os.name != "nt":
        return
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = """
        $ErrorActionPreference = 'Stop'
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl = [System.IO.Directory]::GetAccessControl($env:GWAY_INSTALL_ROOT)
        $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
        if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
            $rules[0].IdentityReference.Value -ne $sid.Value -or
            $rules[0].AccessControlType -ne 'Allow' -or
            $rules[0].FileSystemRights -ne 'FullControl' -or
            [int]$rules[0].InheritanceFlags -ne 3 -or
            [int]$rules[0].PropagationFlags -ne 0) { exit 1 }
    """
    try:
        subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                       env={"SystemRoot": os.environ["SystemRoot"], "GWAY_INSTALL_ROOT": str(root)},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=True)
    except subprocess.SubprocessError:
        raise PermissionError("private installation required") from None


def entry(root, state, args):
    node = state["device"]
    if os.name != "nt" or not sys.flags.isolated or node != socket.gethostname().lower():
        raise PermissionError("not the enrolled workstation")
    if args.command == "receive":
        check_peer(state, os.environ)
        return forward(root, node, read_request())
    if not sys.stdin.isatty() or "SSH_CONNECTION" in os.environ:
        raise PermissionError("interactive desktop required")
    check_private_root(root)
    with Desktop(root, node, args.execute) as desktop:
        print("Desktop provider transport active. Ctrl+C to stop.", file=sys.stderr, flush=True)
        while True:
            desktop.step()
            time.sleep(.1)
