"""Small, fixed diagnostics over the existing principal-bound execution path."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import secrets
import shlex
import sqlite3
import subprocess
import threading

SECTIONS = ("health", "disk", "memory", "services", "network", "revisions", "logs", "deployment")
MAX_NODES = 3
_BATCH = threading.BoundedSemaphore(1)

# Only constants from SECTIONS enter the program. Never accept a path, log
# filter, service name or command from the caller. No raw journal messages.
_PROGRAM = r'''
import json, os, re, shutil, subprocess
from pathlib import Path
def run(*args):
    return subprocess.run(args, timeout=2, check=True, capture_output=True,
                          text=True, env={"LC_ALL":"C","PATH":"/usr/bin:/bin"}).stdout
def read(s):
    if s=="health":
        return {"uptime_seconds":int(float(Path("/proc/uptime").read_text().split()[0])),
                "load_1m":os.getloadavg()[0]}
    if s=="disk":
        d=shutil.disk_usage("/")
        return {"total_bytes":d.total,"free_bytes":d.free}
    if s=="memory":
        m=dict(line.split(":") for line in Path("/proc/meminfo").read_text().splitlines())
        return {k:int(m[k].split()[0])*1024 for k in ("MemTotal","MemAvailable")}
    if s=="services":
        lines=run("/usr/bin/systemctl","--failed","--type=service","--plain","--no-legend","--no-pager")
        return [line.split()[0] for line in lines.splitlines() if line.strip()][:16]
    if s=="network":
        return {p.name:(p/"operstate").read_text().strip()
                for p in sorted(Path("/sys/class/net").iterdir())[:16]}
    if s=="revisions":
        result={}
        for app in ("ocpp-csms","ocpp-reports","gway-agent-ops"):
            p=Path.home()/".local/share"/app/"current"
            if p.is_symlink():
                match=re.search(r"/releases/([a-f0-9]{40}|[a-f0-9]{12})(?:-dev)?(?:/|$)",str(p.resolve()))
                if match: result[app]=match[1]
        return result
    if s=="logs":
        lines=run("/usr/bin/journalctl","-q","--no-pager","--since=-15min","-p","err",
                  "-n","32","-o","json","--output-fields=PRIORITY")
        return {"visible_errors":sum(1 for line in lines.splitlines() if line.startswith("{"))}
out={}
for section in sections:
    try: out[section]=read(section)
    except (OSError,ValueError,KeyError,IndexError,RuntimeError,subprocess.SubprocessError):
        out[section]=None
print(json.dumps(out,allow_nan=False))
'''


def _command(sections):
    script = "sections=" + repr(tuple(s for s in SECTIONS[:-1] if s in sections)) + "\n" + _PROGRAM
    return "/usr/bin/python3 -I -S -c " + shlex.quote(script)


def _sanitize(section, value):
    if section == "services":
        if type(value) is list and len(value) <= 16 and all(
                type(v) is str and re.fullmatch(r"[a-zA-Z0-9_.@:-]{1,100}\.service", v) for v in value):
            return value
    elif type(value) is dict:
        if section == "network":
            if len(value) <= 16 and all(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,15}", k)
                    and v in ("up", "down", "unknown", "dormant", "lowerlayerdown",
                              "testing", "notpresent") for k, v in value.items()):
                return value
        elif section == "revisions":
            if all(k in ("ocpp-csms", "ocpp-reports", "gway-agent-ops") and type(v) is str
                   and re.fullmatch(r"(?:[a-f0-9]{12}|[a-f0-9]{40})", v) for k, v in value.items()):
                return value
        else:
            keys = {"health": {"uptime_seconds", "load_1m"}, "disk": {"free_bytes", "total_bytes"},
                    "memory": {"MemTotal", "MemAvailable"}, "logs": {"visible_errors"}}
            if set(value) == keys.get(section) and all(
                    (type(v) is int or (k == "load_1m" and type(v) is float))
                    and 0 <= v <= (32 if section == "logs" else 2**63-1) for k, v in value.items()):
                return value
    return None


def _deployment(ledger, principal, node):
    from .watchtower_exec_transport import ALL_STATES
    with ledger.read_connection() as db:
        row = db.execute("SELECT state,updated_at FROM requests WHERE principal=? AND node=? "
                         "AND command GLOB 'deployment:*' ORDER BY updated_at DESC LIMIT 1",
                         (principal, node)).fetchone()
    if row and row[0] in ALL_STATES:
        return {"state": row[0], "updated_at": datetime.fromisoformat(row[1]).isoformat()}
    return None


def inspect_nodes(args, *, ledger, principal, execute):
    from .node_exec_contract import validate_command
    nodes, sections = args.get("nodes"), args.get("sections", list(SECTIONS))
    if (set(args) - {"nodes", "sections"} or type(nodes) is not list
            or not 1 <= len(nodes) <= MAX_NODES or type(sections) is not list
            or not 1 <= len(sections) <= len(SECTIONS) or any(s not in SECTIONS for s in sections)):
        raise ValueError("invalid inspection")
    command = _command(sections)
    for node in nodes:
        if type(node) is not str or len(node) > 64:
            raise ValueError("invalid node")
        validate_command(node, command)
    if len(set(nodes)) != len(nodes) or len(set(sections)) != len(sections):
        raise ValueError("duplicate selection")

    def inspect_one(node):
        result = {"node": node, "status": "unavailable", "sections": dict.fromkeys(sections)}
        data = result["sections"]
        if "deployment" in data:
            try:
                data["deployment"] = _deployment(ledger, principal, node)
            except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
                pass
        if set(sections) - {"deployment"}:
            rid = secrets.token_hex(16)
            result["request_id"] = rid
            try:
                receipt = execute(dict(node=node, request_id=rid, command=command, wait_seconds=7))
                if type(receipt) is not dict or receipt.get("request_id") != rid or receipt.get("node") != node:
                    return result
                if receipt.get("status") in ("dispatched", "uncertain", "dispatching", "running", "queued"):
                    return {**result, "status": "pending", "recommended_action": "node_result"}
                raw = receipt.get("stdout")
                if (receipt.get("status") != "succeeded" or receipt.get("truncated") is not False
                        or type(raw) is not str or len(raw) > 8192):
                    return result
                values = json.loads(raw)
                if type(values) is dict:
                    for section in data.keys() - {"deployment"}:
                        data[section] = _sanitize(section, values.get(section))
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
                return result
        known = sum(v is not None for v in data.values())
        result["status"] = "ok" if known == len(data) else "partial" if known else "unavailable"
        return result

    if not _BATCH.acquire(blocking=False):
        return {"status": "busy", "nodes": []}
    try:
        with ThreadPoolExecutor(max_workers=MAX_NODES) as pool:
            return {"nodes": list(pool.map(inspect_one, nodes))}
    finally:
        _BATCH.release()
