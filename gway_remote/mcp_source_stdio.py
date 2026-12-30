"""Bounded MCP stdio client for registered, pinned providers."""
import json
import os
if os.name != "nt":
    import pwd
import re
import stat
from pathlib import Path
import selectors
import subprocess
import time

from .mcp_source_registry import SourceRegistration
from .mcp_tool_scope import required_scope


class SourceProtocolError(RuntimeError):
    """Classified, safe provider error."""

    def __init__(self, code, stage="protocol", retryable=False):
        self.code = code
        self.stage = stage
        self.retryable = retryable
        super().__init__(code)


class ProviderResponseError(SourceProtocolError):
    """An authenticated provider returned a matching, well-formed RPC error."""

    def __init__(self, rpc_code):
        super().__init__("provider_execution_failed")
        self.result_code = ("provider_invalid_arguments" if rpc_code == -32602
                            else "provider_execution_failed")


_MAX_MESSAGE = 262144
_PROTOCOL = "2025-03-26"


def _codex_binary_directory(value):
    """Validate an explicit owner-managed Codex CLI before extending PATH.

    The root-owned policy may point at a same-user symlink (common for CLI
    installations), but the resolved executable and both containing
    directories must be owned by root or this node owner and not writable by
    other users. No shell is invoked and ambient PATH is never inherited.
    """
    path = Path(value)
    try:
        entry = path.lstat()
        resolved = path.resolve(strict=True)
        executable = resolved.stat()
        parent = path.parent.stat()
        target_parent = resolved.parent.stat()
    except (OSError, RuntimeError) as exc:
        raise SourceProtocolError("invalid_provider_runtime") from exc
    owners = (0, os.geteuid())
    if (path.name != "codex" or not (stat.S_ISREG(entry.st_mode)
                                    or stat.S_ISLNK(entry.st_mode))
            or entry.st_uid not in owners
            or not stat.S_ISREG(executable.st_mode)
            or executable.st_uid not in owners
            or executable.st_mode & 0o022
            or not executable.st_mode & 0o111
            or not os.access(path, os.X_OK)
            or any(not stat.S_ISDIR(info.st_mode)
                   or info.st_uid not in owners or info.st_mode & 0o022
                   for info in (parent, target_parent))
            or path.parent.is_symlink() or resolved.parent.is_symlink()):
        raise SourceProtocolError("invalid_provider_runtime")
    return str(path.parent)


def _provider_environment(registration):
    """Minimal node-owned provider context, never the caller's environment."""
    account = pwd.getpwuid(os.geteuid())
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": account.pw_dir}
    # An optional root-managed repository policy, scoped to AgentOps only.
    # The node owns this policy; Watchtower never supplies a repository list.
    if registration.source_id == "agentops":
        policy = Path("/etc/gway-mcp-providers/agentops.repositories")
        if policy.exists():
            info = policy.lstat()
            if (not policy.is_file() or policy.is_symlink() or info.st_uid != 0
                    or info.st_mode & 0o022 or info.st_size > 4096):
                raise SourceProtocolError("untrusted_provider_policy")
            repos = policy.read_text(encoding="utf-8").strip()
            if not repos or any(not re.fullmatch(
                    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", item.strip())
                    or any(part in (".", "..") for part in item.strip().split("/"))
                    for item in repos.split(",")):
                raise SourceProtocolError("invalid_provider_policy")
            env["GWAY_AGENT_ALLOWED_REPOS"] = repos
    if registration.source_id == "agentops":
        # A root-owned, provider-specific runtime policy is the only source of
        # launch inputs. Never inherit the gateway process environment.
        runtime = Path("/etc/gway-mcp-providers/agentops.runtime.json")
        if runtime.exists() or runtime.is_symlink():
            info = runtime.lstat()
            if (not runtime.is_file() or runtime.is_symlink() or info.st_uid != 0
                    or info.st_mode & 0o022 or info.st_size > 4096):
                raise SourceProtocolError("untrusted_provider_runtime")
            try:
                settings = json.loads(runtime.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise SourceProtocolError("invalid_provider_runtime") from exc
            if (type(settings) is not dict or
                    set(settings) not in ({"workspace", "agent_executable"},
                                         {"workspace", "agent_executable", "codex_executable"})
                    or any(type(value) is not str or not value.startswith("/")
                           or ".." in value.split("/") for value in settings.values())):
                raise SourceProtocolError("invalid_provider_runtime")
            workspace = Path(settings["workspace"])
            agent = Path(settings["agent_executable"])
            if (workspace.is_symlink() or not workspace.is_dir()
                    or workspace.stat().st_uid != os.geteuid()
                    or workspace.stat().st_mode & 0o077
                    or agent.is_symlink() or not agent.is_file()
                    or not os.access(agent, os.X_OK) or agent.name != "agent"):
                raise SourceProtocolError("invalid_provider_runtime")
            env["GWAY_AGENT_WORKSPACE_ROOT"] = str(workspace)
            # AgentOps remains first; an independently installed Codex CLI is
            # added only when a protected provider policy names it explicitly.
            codex_dir = (_codex_binary_directory(settings["codex_executable"])
                         if "codex_executable" in settings else None)
            env["PATH"] = str(agent.parent) + (":" + codex_dir if codex_dir else "") + ":" + env["PATH"]
            runtime_dir = Path("/run/user") / str(os.geteuid())
            if (runtime_dir.is_dir() and not runtime_dir.is_symlink()
                    and runtime_dir.stat().st_uid == os.geteuid()
                    and not runtime_dir.stat().st_mode & 0o077):
                env["XDG_RUNTIME_DIR"] = str(runtime_dir)
    return env


class _Session:
    def __init__(self, registration, timeout, *, verified_principal=None, authorized_scope=None):
        if not isinstance(registration, SourceRegistration) or not registration.enabled:
            raise SourceProtocolError("source not enabled")
        from .android_execution_contract import STDIO_SECONDS
        maximum = STDIO_SECONDS if registration.source_id == "android" else 30
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= maximum:
            raise ValueError("invalid timeout")
        self.registration = registration
        self.deadline = time.monotonic() + timeout
        self.buffer = bytearray()
        self.process = None
        self.principal = verified_principal
        self.scope = authorized_scope
        if self.principal is not None:
            from .mcp_principal_admission import owner_bound, validate_principal
            if not owner_bound(registration.source_id) or self.scope not in ("read","execute"):
                raise SourceProtocolError("invalid_provider_identity")
            validate_principal(self.principal)

    def __enter__(self):
        if os.name == "nt":
            from .windows_stdio import WindowsPipes
            self.windows = WindowsPipes(self.registration, self.deadline)
            self.process = self.windows.process
            return self
        # Caller must provision the trusted executable and restricted OS identity.
        # No shell, inherited credentials, network endpoint, or caller-supplied argv.
        if os.geteuid() == 0 or self.registration.run_as != _current_user():
            raise SourceProtocolError("source requires its dedicated non-root service identity")
        env = _provider_environment(self.registration)
        if self.principal is not None:
            env.update(GWAY_PROVIDER_PRINCIPAL=self.principal, GWAY_PROVIDER_SCOPE=self.scope)
        self.process = subprocess.Popen(
            self.registration.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env,
            close_fds=True, start_new_session=True)
        return self

    def __exit__(self, *_):
        if os.name == "nt":
            self.windows.close()
            return
        if self.process is not None:
            try:
                os.killpg(self.process.pid, 15)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, 9)
                except ProcessLookupError:
                    pass
                self.process.wait()
            for stream in (self.process.stdin, self.process.stdout):
                if stream:
                    stream.close()

    def send(self, payload):
        encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(encoded) > _MAX_MESSAGE:
            raise SourceProtocolError("request too large")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise SourceProtocolError("provider_timeout")
        try:
            if os.name == "nt":
                return self.windows.write(encoded)
            self.process.stdin.write(encoded)
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise SourceProtocolError("provider_unavailable") from exc

    def receive(self, request_id):
        with selectors.DefaultSelector() as selector:
            if os.name != "nt":
                selector.register(self.process.stdout, selectors.EVENT_READ)
            while True:
                if b"\n" in self.buffer:
                    line, _, rest = self.buffer.partition(b"\n")
                    self.buffer = bytearray(rest)
                    try:
                        message = json.loads(line)
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise SourceProtocolError("invalid source JSON") from exc
                    if type(message) is not dict or message.get("jsonrpc") != "2.0":
                        raise SourceProtocolError("invalid JSON-RPC envelope")
                    if message.get("id") != request_id:
                        raise SourceProtocolError("unexpected response id")
                    if "error" in message:
                        error = message["error"]
                        if ("result" not in message and type(error) is dict
                                and type(error.get("code")) is int
                                and type(error.get("message")) is str
                                and (error["code"] == -32602
                                     or -32099 <= error["code"] <= -32000)):
                            raise ProviderResponseError(error["code"])
                        raise SourceProtocolError("provider_execution_failed")
                    if type(message.get("result")) is not dict:
                        raise SourceProtocolError("invalid source result")
                    return message["result"]
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise SourceProtocolError("provider_timeout")
                if os.name == "nt":
                    chunk = self.windows.read()
                elif not selector.select(remaining):
                    raise SourceProtocolError("provider_timeout")
                else:
                    chunk = os.read(self.process.stdout.fileno(), 8192)
                if not chunk:
                    raise SourceProtocolError("provider_unavailable")
                self.buffer.extend(chunk)
                if len(self.buffer) > _MAX_MESSAGE:
                    raise SourceProtocolError("source response too large")

    def request(self, request_id, method, params):
        try:
            self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            return self.receive(request_id)
        except SourceProtocolError as exc:
            if exc.code in ("provider_timeout", "provider_unavailable"):
                exc.stage = {"initialize": "initialize", "tools/list": "catalog",
                             "tools/call": "call"}.get(method, "protocol")
            raise

    def initialize(self):
        result = self.request(1, "initialize", {
            "protocolVersion": _PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "gway-source-adapter", "version": "1"}})
        if result.get("protocolVersion") != _PROTOCOL:
            raise SourceProtocolError("unsupported source protocol version")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})


def _current_user():
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


def _check_tool_list(result):
    tools = result.get("tools")
    if type(tools) is not list or len(tools) > 64:
        raise SourceProtocolError("invalid source tool list")
    for tool in tools:
        if type(tool) is not dict or type(tool.get("name")) is not str:
            raise SourceProtocolError("invalid source tool declaration")
    return tools


def list_source_tools(registration, timeout=10, *, requested_tool=None):
    from .mcp_provider_selection import catalog_params
    with _Session(registration, timeout) as session:
        session.initialize()
        return _check_tool_list(session.request(2, "tools/list", catalog_params(registration, requested_tool)))


def call_source_tool(registration, name, arguments, declared_tool, *, authorized_scope="read",
                     timeout=10, invocation_id=None, verified_principal=None,
                     live_catalog=False, expected_scope=None):
    """Execute only the currently declared tool under the caller's scope.

    Re-discovery in the same stdio session prevents a provider from changing
    its declaration between authorization and invocation.
    """
    if (type(name) is not str or type(arguments) is not dict
            or type(live_catalog) is not bool
            or (expected_scope is not None
                and (not live_catalog or expected_scope not in ("read", "execute")))
            or (live_catalog and declared_tool is not None)
            or (not live_catalog and type(declared_tool) is not dict)):
        raise SourceProtocolError("invalid tool call")
    if authorized_scope not in ("read", "execute"):
        raise SourceProtocolError("invalid caller scope")
    if not live_catalog:
        if declared_tool.get("name") != name:
            raise SourceProtocolError("tool declaration mismatch")
        if required_scope(declared_tool) == "execute" and authorized_scope != "execute":
            raise SourceProtocolError("permission_denied")
    from .mcp_principal_admission import owner_bound, validate_principal, validate_owner_arguments
    if owner_bound(registration.source_id):
        validate_principal(verified_principal)
        validate_owner_arguments(arguments)
    elif verified_principal is not None:
        raise SourceProtocolError("unexpected_provider_identity")
    rpc_id = 3
    if invocation_id is not None:
        # Correlation only. Neither this value nor provider input grants authority.
        from .node_exec_contract import validate_request_id
        if authorized_scope != "execute" and registration.source_id not in ("android", "agentops"):
            raise SourceProtocolError("invalid invocation id")
        try:
            rpc_id = validate_request_id(invocation_id)
        except ValueError:
            raise SourceProtocolError("invalid invocation id") from None
    if timeout > 30:
        from .android_execution_contract import STDIO_SECONDS
        if registration.source_id != "android" or name != "scenario_run" or timeout != STDIO_SECONDS:
            raise SourceProtocolError("invalid tool timeout")
    options = {}
    if verified_principal is not None:
        options = {"verified_principal": verified_principal, "authorized_scope": authorized_scope}
    from . import android_path_timing as timing
    measure = (expected_scope is not None or (registration.source_id == "agentops"
               and name == "status" and authorized_scope == "read" and live_catalog
               and not arguments))
    started = time.monotonic_ns()
    with _Session(registration, timeout, **options) as session:
        session.initialize()
        if measure:
            timing.record("provider_initialize_ms", timing.elapsed(started))
        started = time.monotonic_ns()
        from .mcp_provider_selection import catalog_params
        current = _check_tool_list(session.request(2, "tools/list", catalog_params(registration, name)))
        if measure:
            timing.record("provider_list_ms", timing.elapsed(started))
        matching = [tool for tool in current if tool.get("name") == name]
        if live_catalog:
            # Validate the entire live catalog exactly as node discovery does.
            # Authorization and dispatch share this one fresh process.
            from .mcp_source_policy import classify_source_catalog
            try:
                classified = classify_source_catalog(registration, current)
            except (TypeError, ValueError) as exc:
                raise SourceProtocolError("invalid source tool declaration",
                                          stage="discovery") from exc
            matching = [tool for tool in classified["read"] + classified["execute_required"]
                        if tool["name"] == name]
            if len(matching) != 1:
                raise SourceProtocolError("tool_not_found", stage="discovery")
        elif len(matching) != 1 or matching[0] != declared_tool:
            raise SourceProtocolError("tool_declaration_changed")
        scope = required_scope(matching[0])
        if scope == "execute" and authorized_scope != "execute":
            raise SourceProtocolError("permission_denied")
        if expected_scope is not None and scope != expected_scope:
            raise SourceProtocolError("tool_declaration_changed")
        started = time.monotonic_ns()
        try:
            result = session.request(rpc_id, "tools/call", {"name": name, "arguments": arguments})
        except ProviderResponseError as exc:
            if scope != "read":
                # An execute failure may have an uncertain effect. Preserve
                # the existing failure path and never retry the invocation.
                raise
            # The matching live declaration was validated before this call.
            # A known provider RPC error is not a Watchtower admission denial.
            # Discard the provider message/data, exposing only our fixed code.
            result = {"isError": True, "content": [{"type": "text", "text": json.dumps({
                "error": exc.result_code, "retryable": False,
            }, separators=(",", ":"))}]}
        if registration.source_id == "android":
            meta = result.get("_meta")
            if type(meta) is dict and "gway.android_path_timing" in meta:
                raw = meta.pop("gway.android_path_timing")
                if not meta:
                    result.pop("_meta")
                if expected_scope is not None:
                    timing.merge(raw, timing.USB_FIELDS)
        if measure:
            timing.record("provider_handler_ms", timing.elapsed(started))
        if type(result.get("content")) is not list:
            raise SourceProtocolError("invalid tool result")
        return result
