#!/usr/bin/env python3
"""Owner-approved independent receiver maintenance, not an MCP operation.

Use the reviewed source from a root-owned checkout outside any executor job.
The package installer owns all ledger/gate/drain/rollback effects. No charging
or network service, identity, SSH pin or deployment declaration is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys

ROOT = Path("/opt/gway-remote")
SOURCE = Path(__file__).resolve().parents[1]
NODES = ("gway-002", "gway-005", "gway-003")
IDENTITY = Path("/etc/gway-remote/executor-identity.json")
RELAY_FILES = (
    IDENTITY,
    Path("/etc/ssh/sshd_config.d/40-gway-exec-relay.conf"),
    Path("/etc/sudoers.d/gway-exec-relay"),
)
SERVICES = ("ocpp-csms.service", "ocpp-reports-forwarder.service")
MEMORY = 512 * 2**20
ORDINARY_MEMORY = 128 * 2**20


def run(argv, *, timeout=30, input=None):
    # Do not include subprocess output, argv or credentials in failure logs.
    result = subprocess.run(argv, input=input, text=True, capture_output=True,
                            timeout=timeout, check=False)
    if result.returncode:
        # Only the fixed program name, never paths, arguments or output.
        raise RuntimeError(f"{Path(argv[0]).name} failed (exit {result.returncode})")
    return result.stdout.strip()


def trusted_directory(path):
    for directory in (path, *path.parents):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("untrusted root-owned maintenance source/directory")


def require_independent(cgroup):
    if any(re.fullmatch(r"gway-exec-[0-9a-f]{32}\.service", part)
           for line in cgroup.splitlines() for part in line.split("/")):
        raise PermissionError("receiver maintenance must run outside node_exec")
    if not any(line.startswith("0::/") for line in cgroup.splitlines()):
        raise RuntimeError("cgroup v2 context unavailable")


def verify_source(revision):
    if os.geteuid() != 0 or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise PermissionError("root operator and exact reviewed revision required")
    require_independent(Path("/proc/self/cgroup").read_text())
    trusted_directory(SOURCE)
    if run(["git", "-C", str(SOURCE), "rev-parse", "--verify", "HEAD"]) != revision:
        raise RuntimeError("reviewed source revision mismatch")
    if run(["git", "-C", str(SOURCE), "status", "--porcelain", "--untracked-files=all"]):
        raise RuntimeError("dirty maintenance source")
    sys.path.insert(0, str(SOURCE))


def require_node(node, host):
    if node not in NODES or host != node:
        raise PermissionError("only the separately approved local satellite is eligible")


def fingerprint():
    files = {}
    for path in RELAY_FILES:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("untrusted identity/relay file")
        files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    units = {}
    for service in SERVICES:
        run(["systemctl", "is-active", "--quiet", service])
        units[service] = run(["systemctl", "show", service, "-p", "MainPID",
                              "-p", "ExecMainStartTimestampMonotonic"])
    return files, units


def require_capacity(slots, memory):
    if type(slots) is not int or not 3 <= slots <= 8:
        raise RuntimeError("standard requires two slots plus ordinary headroom")
    if type(memory) is not int or memory < MEMORY + ORDINARY_MEMORY:
        raise RuntimeError("standard and ordinary memory reserve do not fit")


def request_for(node):
    return {"operation": "runtime_profiles", "node": node,
            "request_id": secrets.token_hex(16)}


def verify_capability(reply, request):
    if type(reply) is not dict or any(reply.get(k) != request[k] for k in ("node", "request_id")):
        raise RuntimeError("uncorrelated receiver capability response")
    if (reply.get("profile_version") != 2 or reply.get("memory_profile_version") != 3
            or reply.get("profiles", {}).get("standard") != 300
            or reply.get("profile_memory_bytes", {}).get("standard") != MEMORY
            or reply.get("profile_slot_costs", {}).get("standard") != 2):
        raise RuntimeError("receiver does not advertise standard v3 runtime and memory")
    require_capacity(reply.get("slot_capacity"), reply.get("memory_capacity_bytes"))
    if reply.get("concurrent_jobs_per_node") != reply["slot_capacity"]:
        raise RuntimeError("receiver slot capacity mismatch")
    return {"runtime_seconds": 300, "memory_max_bytes": MEMORY, "profile_version": 3,
            "slots": 2, "slot_capacity": reply["slot_capacity"],
            "memory_capacity_bytes": reply["memory_capacity_bytes"]}


def run_as(user, source, code, payload=None):
    return json.loads(run(
        ["runuser", "-u", user, "--", "/usr/bin/python3", "-I", "-B", "-c",
         "import sys,json;sys.path.insert(0,sys.argv.pop(1));" + code, str(source)],
        input=None if payload is None else json.dumps(payload), timeout=45))


def live_package():
    trusted_directory(ROOT)
    current = ROOT / "gway_remote"
    info = current.lstat()
    if not stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
        raise RuntimeError("unrecognized receiver package pointer")
    target = current.resolve(strict=True)
    if not re.fullmatch(r"\.package-releases/[0-9a-f]{64}/gway_remote",
                        str(target.relative_to(ROOT))):
        raise RuntimeError("unmanaged receiver package target")
    trusted_directory(target)
    for journal in (".executor-update.json", ".executor-identity-transition.json"):
        path = ROOT / journal
        if journal == ".executor-identity-transition.json" and path.exists() and not path.is_symlink():
            info = path.lstat()
            if (stat.S_ISREG(info.st_mode) and info.st_uid == 0
                    and not info.st_mode & 0o077 and info.st_size <= 4096
                    and json.loads(path.read_text()).get("phase") in ("complete", "rolled_back")):
                continue
        if os.path.lexists(path):
            raise RuntimeError("unfinished executor transition; explicit recovery required")
    return target.parent


def node_reconcile(node, revision, *, apply):
    from gway_remote.node_exec_identity import selected_user
    from gway_remote.node_exec_profile_policy import allowed_profiles
    from gway_remote.node_exec_worker import configured_max_active, profile_memory_capacity, memory_delegated
    require_node(node, socket.gethostname().split(".", 1)[0])
    previous = live_package()
    before = fingerprint()
    user = selected_user()
    if not memory_delegated(pwd.getpwnam(user).pw_uid):
        raise RuntimeError("executor memory controller unavailable or not delegated")
    run(["/usr/bin/python3", "-I", "-B", str(SOURCE / "scripts/verify-exec-relay-policy.py"),
         "--user", user])
    require_capacity(configured_max_active(), profile_memory_capacity())
    profiles = allowed_profiles(node)
    # In an existing installation prove the selected manager is usable before
    # freezing admission. Use the installed worker's validated environment.
    run_as(user, previous,
           "from gway_remote.node_exec_worker import user_manager_env;import subprocess;"
           "subprocess.run(['systemctl','--user','is-active','--quiet','default.target'],"
           "env=user_manager_env(),check=True,timeout=5);print(json.dumps(True))")
    summary = {"node": node, "revision": revision, "previous_package": previous.name,
               "selected_user": user, "standard_already_enabled": "standard" in profiles}
    if not apply:
        return {"phase": "node-plan", **summary}
    require_standard(profiles)
    installer = SOURCE / "scripts/install-package-archive.py"
    installed = json.loads(run(
        ["/usr/bin/python3", "-I", "-B", str(installer), "--source", str(SOURCE),
         "--root", str(ROOT), "--guard-executor", "--maintenance-transition"], timeout=1100))
    actual = live_package()
    if actual.name != installed.get("sha256"):
        raise RuntimeError("receiver pointer does not match installer receipt")
    if fingerprint() != before or selected_user() != user:
        raise RuntimeError("charging services or relay/identity changed during maintenance")
    run(["/usr/bin/python3", "-I", "-B", str(SOURCE / "scripts/verify-exec-relay-policy.py"),
         "--user", user])
    require_standard(allowed_profiles(node))
    request = request_for(node)
    reply = run_as(user, actual,
                   "from gway_remote.node_exec_protocol import serve_one;"
                   "print(json.dumps(serve_one(json.dumps(json.load(sys.stdin)).encode())))",
                   request)
    capability = verify_capability(reply, request)
    if fingerprint() != before:
        raise RuntimeError("charging services or relay/identity changed during capability verification")
    return {"phase": "node-applied", **summary, "package": actual.name,
            "package_changed": installed["changed"], "policy_changed": False,
            "local_capability": capability, "gateway_verified": False}


def require_standard(profiles):
    if type(profiles) is not dict or profiles.get("standard") != 300:
        raise PermissionError("existing standard profile required")


def gateway_reconcile(node, revision, *, preflight=False):
    from gway_remote.managed_satellite import _gateway_probe_source
    if node not in NODES or re.fullmatch(r"gway-[0-9]+", socket.gethostname().split(".", 1)[0]):
        raise PermissionError("gateway-local owner operation required")
    run(["systemctl", "is-active", "--quiet", "gway-mcp-gateway.service"])
    user = run(["systemctl", "show", "gway-mcp-gateway.service", "-p", "User", "--value"])
    if not user or user == "root":
        raise PermissionError("dedicated effective gateway account required")
    active = _gateway_probe_source()
    if active.name != revision:
        raise RuntimeError("gateway has not activated the reviewed revision")
    def check_current():
        effective = run_as(user, active,
                           "from gway_remote.watchtower_exec_service import configured_transports;"
                           "from gway_remote.node_registry_inventory import require_execution;"
                           "from gway_remote.node_exec_profile_policy import allowed_profiles;"
                           "node=json.load(sys.stdin);"
                           "require_execution(node, configured_transports()[node].node);"
                           "print(json.dumps(allowed_profiles(node)))", node)
        if _gateway_probe_source() != active:
            raise RuntimeError("gateway runtime changed during policy verification")
        require_standard(effective)

    check_current()
    if preflight:
        return {"phase": "gateway-plan", "node": node, "revision": revision,
                "policy_changed": False, "gateway_verified": False}
    request = request_for(node)
    reply = run_as(user, active,
                   "from gway_remote.watchtower_exec_service import configured_transports;"
                   "from gway_remote.node_exec_contract import MEMORY_PROFILE_VERSION;"
                   "assert MEMORY_PROFILE_VERSION==3;"
                   "request=json.load(sys.stdin);"
                   "print(json.dumps(configured_transports()[request['node']].invoke(request)))",
                   request)
    capability = verify_capability(reply, request)
    if _gateway_probe_source() != active:
        raise RuntimeError("gateway runtime changed during capability probe")
    check_current()
    return {"phase": "gateway-applied", "node": node, "revision": revision,
            "gateway_runtime": active.name, "policy_changed": False,
            "remote_capability": capability, "terminal_execution_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("node-plan", "node-apply", "gateway-plan", "gateway-apply"))
    parser.add_argument("node", choices=NODES)
    parser.add_argument("revision")
    args = parser.parse_args()
    try:
        verify_source(args.revision)
        if args.phase in ("gateway-plan", "gateway-apply"):
            summary = gateway_reconcile(args.node, args.revision, preflight=args.phase == "gateway-plan")
        else:
            summary = node_reconcile(args.node, args.revision, apply=args.phase == "node-apply")
        print(json.dumps(summary, sort_keys=True))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        # Preserve canonical installer's failure/fence; do not retry or thaw.
        # Exception class is safe; never print arbitrary subprocess stderr,
        # policy contents, tokens or credentials. Internal stages emit only
        # sanitized receipts and retain the actual gate journal for recovery.
        print("receiver/profile maintenance refused: " + args.phase + ": " + type(exc).__name__,
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
