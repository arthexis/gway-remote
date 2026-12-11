"""Node-owned MCP ingress restriction for the 003 satellite pilot.

Independent from bearer scopes, task owner admission and general node_exec.
The upstream AgentOps legacy GWAY_AGENT_ALLOWED_REPOS is not an admission gate.
"""
import json
import hashlib
import re
import socket
from pathlib import Path
from . import satellite_provision as local

READ = frozenset(("status",))
REF_READ = frozenset(("preview","observe","report"))
EXECUTE = frozenset(("submit",))

def applies(registration):
    return registration.source_id=="agentops" and socket.gethostname().split(".")[0]==local.NODE

def policy(registration):
    try:
        p=json.loads(local.protected_policy(local.AGENTOPS_POLICY))
    except FileNotFoundError:
        if local.AGENTOPS_POLICY.is_symlink():
            raise ValueError("unsafe satellite policy")
        return None
    if (type(p) is not dict or set(p)!={"session","revision","repositories","evidence_sha256","enabled","runtime_sha256"}
            or p["enabled"] is not True or p["revision"]!=registration.revision
            or not re.fullmatch("[a-f0-9]{32}",p["session"])
            or not re.fullmatch("[a-f0-9]{64}",p["evidence_sha256"])):
        raise ValueError("invalid satellite authorization")
    local.validate_agentops_repositories(p["repositories"])
    runtime=local.protected_policy(local.AGENTOPS_PROVIDER/"agentops.runtime.json")
    if hashlib.sha256(runtime).hexdigest()!=p["runtime_sha256"]:
        raise ValueError("satellite AgentOps runtime changed")
    expected=local.AGENTOPS_ROOT/"releases"/p["revision"]/"bin/agent-mcp"
    if Path(registration.executable).resolve(strict=True)!=expected:
        raise ValueError("provider revision mismatch")
    return p

def permitted_tools(registration):
    if not applies(registration):
        return None
    return READ | (REF_READ | EXECUTE if policy(registration) else frozenset())

def authorize(registration,name,args,scope):
    if not applies(registration):
        return
    p=policy(registration)
    if name=="status" and args=={}:
        return
    if p is None or name not in REF_READ | EXECUTE:
        raise ValueError("satellite AgentOps tool not authorized")
    ref=args.get("ref")
    if not isinstance(ref,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*",ref) or ref.split("#")[0] not in p["repositories"]:
        raise ValueError("satellite AgentOps repository not authorized")
    if name in EXECUTE and scope!="execute":
        raise ValueError("satellite AgentOps execution scope required")
