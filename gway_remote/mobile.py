"""Explicit mobile operations; no arbitrary shell execution."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import platform
import json
import tempfile
import subprocess
import shutil

from .benchmark import echo
from . import mobile_odoo_opportunities
from . import agent_ops_adapter, mobile_deployments, mobile_deploy_dispatch, mobile_deploy_follow, mobile_odoo_quotations, mobile_liturgia
from .codex_views import list_tasks, task_detail
from .codex_issue_views import list_assignments
from .csms_health import csms_probe
from .status import status

LCD_DIR = Path.home() / ".local" / "state" / "lcd-lockfiles"
LCD_EVENT = "lcd-event-mobile.lck"
SOUNDS = ("ok", "notice", "attention", "warning", "error", "busy", "critical")

CSMS_VIEWS = {
    "status": ("status",),
    "chargers": ("cps",),  # stable mobile alias for the documented CLI command
    "charge-points": ("cps",),
    "transactions": ("txn",),
    "events": ("events",),
    "alerts": ("alerts",),
    "rfid-report": ("rfid", "report"),
    "report": ("report",),
}


_CSMS_MOBILE_JSON = {
    "status": ("ocpp-csms/status/v1", ()),
    "chargers": ("ocpp-csms/status/v1", ()),
    "charge-points": ("ocpp-csms/status/v1", ()),
    "events": ("ocpp-csms/events/v1", ("--limit", "50")),
    "alerts": ("ocpp-csms/alert/v1", ("--limit", "50")),
}


def csms_view(arguments):
    if not isinstance(arguments, dict) or "view" not in arguments or set(arguments) - {"view", "format"}:
        raise ValueError("invalid_arguments")
    view = arguments["view"]
    if not isinstance(view, str) or view not in CSMS_VIEWS:
        raise ValueError("invalid_csms_view")
    mode = arguments.get("format", "text")
    if mode not in ("text", "cards"):
        raise ValueError("invalid_csms_format")
    structured = _CSMS_MOBILE_JSON.get(view) if mode == "cards" else None
    flags = (*structured[1], "--json") if structured else ()
    executable = shutil.which("ocpp-csms") or str(Path.home() / ".local/bin/ocpp-csms")
    if not Path(executable).is_file():
        raise RuntimeError("csms_cli_not_found")
    try:
        completed = subprocess.run(
            [executable, "--data-dir", str(Path.home() / "ocpp-csms-data"), *CSMS_VIEWS[view], *flags],
            capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("csms_command_failed")
    if completed.returncode:
        raise RuntimeError("csms_command_failed")
    output = completed.stdout
    if structured:
        if len(output.encode("utf-8")) > 65536:
            raise RuntimeError("csms_response_too_large")
        try:
            result = json.loads(output)
        except ValueError as exc:
            raise RuntimeError("csms_invalid_response") from exc
        if not isinstance(result, dict) or result.get("schema") != structured[0] or not isinstance(result.get("data"), dict):
            raise RuntimeError("csms_invalid_response")
        return {"view": view, "payload": result, "truncated": False}
    return {"view": view, "output": output[:65536], "truncated": len(output) > 65536}

OPERATIONS = {"probe-csms": csms_probe, "status": status,
              "status-quick": lambda: status(depth="quick")}


def commands():
    return ([{"name": "odoo-opportunities", "read_only": True, "arguments": {
                 "limit": {"type": "integer", "min": 1, "max": 30, "required": False},
                 "page": {"type": "integer", "min": 1, "max": 1000, "required": False}}},
             {"name": "liturgia-read", "read_only": True, "arguments": {"tool": {"type": "choice", "choices": sorted(mobile_liturgia.TOOLS), "required": True}, "arguments": {"type": "object", "required": True}}},
             {"name": "odoo-quotations", "read_only": True, "arguments": {
                 "query": {"type": "string", "max_length": 80, "required": False},
                 "limit": {"type": "integer", "min": 1, "max": 30, "required": False},
                 "page": {"type": "integer", "min": 1, "max": 1000, "required": False},
                 "details": {"type": "boolean", "required": False}}},
             {"name": "deployments-follow", "read_only": True, "arguments": {
                 "request_id": {"type": "string", "required": True}}},
             {"name": "deployments-observe", "read_only": True, "arguments": {
                 "request_id": {"type": "string", "required": True}}},
             {"name": "deployments-dispatch", "read_only": False, "arguments": {
                 "target": {"type": "choice", "choices": ["all"] + [name for name, _ in mobile_deployments.TARGETS], "required": True},
                 "request_id": {"type": "string", "required": True},
                 "confirm": {"type": "boolean", "required": True},
                 "node": {"type": "choice", "choices": ["gway-001"], "required": False}}},
             {"name": "deployments-overview", "read_only": True, "arguments": {}},
             {"name": "deployments-targets", "read_only": True, "arguments": {
                 "target": {"type": "choice", "choices": [name for name, _ in mobile_deployments.TARGETS],
                            "required": True}}},
             {"name": "deployments-progress", "read_only": True, "arguments": {}},
             {"name": "deployments-validate", "read_only": True, "arguments": {
                 "target": {"type": "choice", "choices": ["all"] + [name for name, _ in mobile_deployments.TARGETS],
                            "required": True}}}]
            + [{"name": "agent-preview", "read_only": True, "arguments": {
                "execution_mode": {"type": "string", "required": True},
                "ref": {"type": "string", "required": True}}}]
            + [{"name": name, "arguments": {}, "read_only": True} for name in OPERATIONS]
            + [{"name": "agent-observe", "read_only": True, "arguments": {
                "ref": {"type": "string", "required": True},
                "at": {"type": "string", "required": True}}}]
            + [{"name": "agent-issue", "read_only": False, "arguments": {
                "execution_mode": {"type": "string", "required": True},
                "ref": {"type": "string", "required": True},
                "at": {"type": "string", "required": True}}}]
            + [{"name": "agent-issues", "read_only": True, "arguments": {}},
                {"name": "agent-status", "read_only": True, "arguments": {}},
                {"name": "agent-issues-page", "read_only": True,
                 "arguments": {"limit": {"type": "integer", "min": 1, "max": 50, "required": False},
                               "cursor": {"type": "string", "max_length": 768, "required": False}}},
                {"name": "agent-history", "read_only": True, "arguments": {"limit": {"type": "integer", "min": 1, "max": 50, "required": False}}}]
            + [{"name": "codex-issues", "read_only": True, "arguments": {}},
                {"name": "codex-tasks", "read_only": True, "arguments": {}},
                {"name": "codex-task", "read_only": True, "arguments": {
                    "task_id": {"type": "string", "required": True}}}]
            + [{"name": "benchmark-echo", "read_only": True, "arguments": {
                "payload": {"type": "string", "max_length": 4096, "required": True}}}]
            + [{"name": "csms-view", "read_only": True, "arguments": {
                "view": {"type": "choice", "choices": list(CSMS_VIEWS), "required": True},
                 "format": {"type": "choice", "choices": ["text", "cards"], "required": False}}}]
            + [               {"name": "sound-motifs", "read_only": True, "arguments": {}},
               {"name": "node-notification", "read_only": False, "arguments": {
                 "node": {"type": "string", "required": True},
                 "lcd": {"type": "object", "required": False},
                 "sound": {"type": "choice", "choices": list(SOUNDS), "required": False}}},
               {"name": "sound-play", "read_only": False, "arguments": {
                "sound": {"type": "choice", "choices": list(SOUNDS), "required": True},
                "motif": {"type": "string", "required": False}}},
               {"name": "lcd-message", "read_only": False, "arguments": {
                "line1": {"type": "string", "max_length": 16, "required": True},
                "line2": {"type": "string", "max_length": 16, "required": True},
                "duration_seconds": {"type": "integer", "min": 30, "max": 300, "required": False}}}])


def _lcd_args(arguments):
    if not isinstance(arguments, dict) or not {"line1", "line2"} <= set(arguments) or set(arguments) - {"line1", "line2", "duration_seconds"}:
        raise ValueError("invalid_arguments")
    duration = arguments.get("duration_seconds", 30)
    if type(duration) is not int or not 30 <= duration <= 300 or duration % 30:
        raise ValueError("invalid_lcd_duration")
    lines = [arguments["line1"], arguments["line2"]]
    if any(not isinstance(line, str) or len(line) > 16 or
           any(ord(char) < 32 or ord(char) > 126 for char in line) for line in lines):
        raise ValueError("lcd_lines_must_be_16_printable_ascii_characters_or_less")
    if not any(lines):
        raise ValueError("lcd_message_empty")
    return lines, duration


def lcd_message(arguments):
    lines, duration = _lcd_args(arguments)
    # The existing gway-lcd-sound runner consumes event lockfiles and
    # resumes its normal rotation when this timestamp expires.
    LCD_DIR.mkdir(parents=True, exist_ok=True)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=duration)).isoformat()
    fd, name = tempfile.mkstemp(prefix=".lcd-mobile-", dir=LCD_DIR)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(f"{lines[0]}\n{lines[1]}\n{expires}\n")
        os.replace(name, LCD_DIR / LCD_EVENT)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return {"queued": True, "duration_seconds": duration}


def sound_motifs(arguments):
    if arguments:
        raise ValueError("invalid_arguments")
    try:
        completed = subprocess.run(["/usr/local/bin/sound", "--list-motifs"],
                                   check=True, timeout=8, capture_output=True, text=True)
        motifs = json.loads(completed.stdout)
        if not isinstance(motifs, list) or any(not isinstance(m, str) for m in motifs):
            raise ValueError("invalid motif list")
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
        raise RuntimeError("sound_motifs_failed")
    return {"motifs": motifs}


def sound_play(arguments):
    if (not isinstance(arguments, dict) or set(arguments) - {"sound", "motif"} or
            arguments.get("sound") not in SOUNDS):
        raise ValueError("invalid_sound")
    motif = arguments.get("motif")
    if motif is not None and (not isinstance(motif, str) or
                              not motif or motif.startswith("-") or len(motif) > 100 or
                              any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in motif)):
        raise ValueError("invalid_motif")
    cmd = ["/usr/local/bin/sound"]
    if motif:
        cmd.extend(["--motif", motif])
    cmd.append(arguments["sound"])
    try:
        subprocess.run(cmd, check=True, timeout=8,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise RuntimeError("sound_play_failed")
    result = {"played": arguments["sound"]}
    if motif:
        result["motif"] = motif
    return result


def node_notification(arguments, *, node_identity=platform.node, queue_lcd=lcd_message, play_sound=sound_play):
    """One explicit mobile request, bound to the local node, never forwarded."""
    if type(arguments) is not dict or set(arguments) - {"node", "lcd", "sound"}:
        raise ValueError("invalid_notification_request")
    node = arguments.get("node")
    if type(node) is not str or not node or node != node_identity():
        raise ValueError("notification_destination_not_available")
    # Validate all requested actions before starting either one.
    if "lcd" not in arguments and "sound" not in arguments:
        raise ValueError("notification_empty")
    if "lcd" in arguments:
        _lcd_args(arguments["lcd"])
    if "sound" in arguments and arguments["sound"] not in SOUNDS:
        raise ValueError("invalid_sound")
    result = {"origin": node, "destination": node, "lcd": "not_requested", "sound": "not_requested"}
    if "lcd" in arguments:
        try:
            queue_lcd(arguments["lcd"])
            result["lcd"] = "queued"
        except Exception:
            result["lcd"] = "failed"
    if "sound" in arguments:
        try:
            play_sound({"sound": arguments["sound"]})
            result["sound"] = "played"
        except Exception:
            result["sound"] = "failed"
    return result


def codex_mobile(name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("invalid_arguments")
    if name == "codex-tasks":
        if arguments:
            raise ValueError("invalid_arguments")
        return list_tasks()
    if set(arguments) != {"task_id"} or not isinstance(arguments["task_id"], str):
        raise ValueError("invalid_arguments")
    return task_detail(arguments["task_id"])


def execute(name, arguments):
    if name == "odoo-opportunities":
        return mobile_odoo_opportunities.search(arguments)
    if name == "liturgia-read":
        return mobile_liturgia.read(arguments)
    if name == "odoo-quotations":
        return mobile_odoo_quotations.search(arguments)
    if name == "deployments-follow":
        return mobile_deploy_follow.snapshot(arguments)
    if name == "deployments-observe":
        return mobile_deploy_dispatch.observe(arguments)
    if name == "deployments-dispatch":
        return mobile_deploy_dispatch.dispatch(arguments)
    if name == "deployments-overview":
        return mobile_deployments.overview(arguments)
    if name == "deployments-targets":
        return mobile_deployments.destination_view(arguments)
    if name == "deployments-progress":
        return mobile_deployments.progress(arguments)
    if name == "deployments-validate":
        return mobile_deployments.validate_selection(arguments)
    if name == "agent-preview":
        return agent_ops_adapter.preview_issue(arguments)
    if name == "agent-observe":
        return agent_ops_adapter.observe_issue(arguments)
    if name == "agent-issue":
        return agent_ops_adapter.send_issue(arguments)
    if name == "agent-issues":
        return agent_ops_adapter.issues(arguments)
    if name == "agent-issues-page":
        return agent_ops_adapter.issues_page(arguments)
    if name == "agent-history":
        return agent_ops_adapter.history(arguments)
    if name == "agent-status":
        return agent_ops_adapter.status(arguments)
    if name == "codex-issues":
        if not isinstance(arguments, dict) or arguments:
            raise ValueError("invalid_arguments")
        return list_assignments()
    if name in ("codex-tasks", "codex-task"):
        return codex_mobile(name, arguments)
    if name == "benchmark-echo":
        return echo(arguments)
    if name == "csms-view":
        return csms_view(arguments)
    if name == "sound-motifs":
        return sound_motifs(arguments)
    if name == "node-notification":
        return node_notification(arguments)
    if name == "sound-play":
        return sound_play(arguments)
    if name == "lcd-message":
        return lcd_message(arguments)
    if not isinstance(name, str) or name not in OPERATIONS:
        raise ValueError("unknown_command")
    if not isinstance(arguments, dict) or arguments:
        raise ValueError("invalid_arguments")
    return OPERATIONS[name]()
