"""Narrow adapter to the installed Agent Ops CLI, without shell or queue access."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess

MAX_OUTPUT = 1024 * 1024


def _agent_path():
    executable = shutil.which("agent") or str(Path.home() / ".local/bin/agent")
    if not Path(executable).is_file():
        raise RuntimeError("agent_cli_not_found")
    return executable


class AgentOpsError(RuntimeError):
    """Non-sensitive, stable CLI failure code for the authenticated API."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _run(arguments):
    command = arguments[0]
    # A synchronous issue invocation can run longer than the read APIs.
    # Do not automatically retry timeouts: the dispatch may have been accepted.
    timeout = 20 if command in ("issues", "issues-page", "history", "status", "observe", "submit", "preview") else 1800
    env = os.environ.copy()
    if command in ("issues", "submit", "preview"):
        from .target_export import export_targets
        repositories = tuple(row["repository"] for row in export_targets()["targets"])
        if not repositories:
            raise AgentOpsError("agent_repository_allowlist_missing")
        env["GWAY_AGENT_ALLOWED_REPOS"] = ",".join(repositories)
    try:
        completed = subprocess.run(
            [_agent_path(), *arguments, "--json"],
            capture_output=True, text=True, timeout=timeout, check=False, env=env)
    except subprocess.TimeoutExpired as exc:
        raise AgentOpsError("agent_result_unconfirmed" if command in ("issue", "submit")
                            else "agent_cli_timeout") from exc
    except OSError as exc:
        raise AgentOpsError("agent_cli_failed") from exc
    if len(completed.stdout) > MAX_OUTPUT:
        raise AgentOpsError("agent_response_too_large")
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, ValueError) as exc:
        raise AgentOpsError("agent_invalid_json") from exc
    if (not isinstance(payload, dict) or payload.get("schema_version") != 1
            or payload.get("command") != command
            or not isinstance(payload.get("status"), str)
            or "data" not in payload or "error" not in payload):
        raise AgentOpsError("agent_invalid_contract")
    status = payload["status"]
    if completed.returncode != 0 or status not in ("ok", "finished"):
        codes = {"busy": "agent_busy", "duplicate": "agent_duplicate"}
        detail = payload.get("error")
        reason = detail.get("code") if isinstance(detail, dict) else None
        if isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason):
            raise AgentOpsError(reason if reason.startswith("agent_") else "agent_" + reason)
        raise AgentOpsError(codes.get(status, "agent_execution_failed"))
    if command == "issue" and status != "finished":
        raise AgentOpsError("agent_result_unconfirmed")
    if command != "issue" and status != "ok":
        raise AgentOpsError("agent_invalid_contract")
    if not isinstance(payload["data"], dict):
        raise AgentOpsError("agent_invalid_contract")
    return payload


def issues(arguments):
    if type(arguments) is not dict or arguments:
        raise ValueError("invalid_arguments")
    return _run(["issues"])


def _limited_arguments(arguments, maximum, *, cursor=False):
    allowed = {"limit", "cursor"} if cursor else {"limit"}
    if type(arguments) is not dict or set(arguments) - allowed:
        raise ValueError("invalid_arguments")
    limit = arguments.get("limit", 25)
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError("invalid_arguments")
    return limit


def issues_page(arguments):
    limit = _limited_arguments(arguments, 50, cursor=True)
    argv = ["issues-page", "--limit", str(limit)]
    if "cursor" in arguments:
        cursor = arguments["cursor"]
        if type(cursor) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,768}", cursor):
            raise ValueError("invalid_arguments")
        argv.append("--cursor=" + cursor)
    payload = _run(argv)
    data = payload["data"]
    rows, next_cursor = data.get("issues"), data.get("next_cursor")
    if (not isinstance(rows, list) or len(rows) > limit or "next_cursor" not in data
            or not all(
                isinstance(row, dict) and isinstance(row.get("repository"), str)
                and type(row.get("number")) is int and row["number"] > 0
                and ISSUE_REF.fullmatch(f"{row['repository']}#{row['number']}")
                for row in rows)
            or (next_cursor is not None and (type(next_cursor) is not str
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,768}", next_cursor)))):
        raise AgentOpsError("agent_invalid_contract")
    return payload


def history(arguments):
    # The operator credential is validated on HTTP ingress. These are the
    # node's own accepted records, not the unrelated appliance deploy catalog.
    limit = _limited_arguments(arguments, 50)
    payload = _run(["history", "--limit", str(limit)])
    rows = payload["data"].get("executions")
    if type(rows) is not list or len(rows) > limit:
        raise AgentOpsError("agent_invalid_contract")
    scoped = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ref, at, state = (row.get(key) for key in ("issue", "at", "state"))
        if (isinstance(ref, str) and ISSUE_REF.fullmatch(ref)
                and isinstance(at, str) and re.fullmatch(r"[0-9TZ:+.-]{10,40}", at)
                and isinstance(state, str) and re.fullmatch(r"[a-z_]{1,40}", state)):
            scoped.append({"issue": ref, "at": at, "state": state})
    return {**payload, "data": {"executions": scoped}}

def status(arguments):
    if type(arguments) is not dict or arguments:
        raise ValueError("invalid_arguments")
    return _run(["status"])

# The Agent Ops CLI is responsible for trust gating and deduplicating an
# identical issue/timestamp submission. Remote must never mint a replacement
# timestamp on a retry.
ISSUE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}#[1-9][0-9]*$")


_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"
)


def _utc_timestamp(value):
    """Canonical UTC instant shared by submission and observation.

    Agent Ops stores microsecond-precision UTC identities internally.
    """
    if type(value) is not str or not _TIMESTAMP.fullmatch(value):
        raise ValueError("invalid_timestamp")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.utcoffset() is None:
            raise ValueError("invalid_timestamp")
        return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except ValueError as exc:
        raise ValueError("invalid_timestamp") from exc


def _require_automatic(arguments):
    if type(arguments) is not dict or type(arguments.get("execution_mode")) is not str or arguments["execution_mode"] != "automatic":
        raise ValueError("invalid_execution_mode")


def send_issue(arguments):
    _require_automatic(arguments)
    if set(arguments) != {"ref", "at", "execution_mode"}:
        raise ValueError("invalid_arguments")
    ref, at = arguments["ref"], arguments["at"]
    if type(ref) is not str or not ISSUE_REF.fullmatch(ref):
        raise ValueError("invalid_issue_ref")
    return _run(["submit", ref, "--at", _utc_timestamp(at), "--origin", "remote-api", "--execution-mode", arguments["execution_mode"]])


def observe_issue(arguments):
    if type(arguments) is not dict or set(arguments) != {"ref", "at"}:
        raise ValueError("invalid_arguments")
    ref, at = arguments["ref"], arguments["at"]
    if type(ref) is not str or not ISSUE_REF.fullmatch(ref):
        raise ValueError("invalid_issue_ref")
    return _run(["observe", ref, "--at", _utc_timestamp(at)])


def preview_issue(arguments):
    _require_automatic(arguments)
    if set(arguments) != {"ref", "execution_mode"}:
        raise ValueError("invalid_arguments")
    ref = arguments["ref"]
    if type(ref) is not str or not ISSUE_REF.fullmatch(ref):
        raise ValueError("invalid_issue_ref")
    return _run(["preview", ref, "--execution-mode", arguments["execution_mode"]])
