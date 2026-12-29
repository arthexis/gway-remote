"""Private relay contract and registered executable adapter.

No access to Watchtower ledgers, membership configuration or grant policy.
"""
import json
import os
from pathlib import Path
import re
import subprocess

from .node_exec_internal_wire import COORDINATION_OPS as OPS

HEX = re.compile(r"[a-f0-9]{64}\Z")
TOKEN = re.compile(r"[a-f0-9]{32}\Z")
NODE = re.compile(r"gway-[0-9]{3}\Z")
MAX_BATCH = 32
QUOTA_OUTCOMES = frozenset(("eligible", "denied", "unknown"))


def require(ok):
    if not ok:
        raise ValueError("agentops_coordination_unavailable")


def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def entry(row, *, decision=False):
    keys = {"repo","identity","token","state"}
    if type(row) is dict and row.get("kind") == "quota_probe":
        terminal = row.get("state") == ("released" if decision else "terminal")
        if "withdraw" in row:
            require(not decision and terminal and row["withdraw"] is True and row.get("outcome") == "unknown")
            keys.add("withdraw")
        if "issue_identity" in row:
            require(not decision and not terminal and matches(HEX, row["issue_identity"]))
            keys.add("issue_identity")
        require(set(row) == keys | {"kind"} | ({"outcome"} if terminal else set())
                and matches(HEX,row["repo"]) and matches(HEX,row["identity"])
                and matches(TOKEN,row["token"])
                and row["state"] in (("reserved","busy","replayed","released") if decision else ("pending","terminal"))
                and (not terminal or row["outcome"] in QUOTA_OUTCOMES))
        return row
    require(type(row) is dict and (set(row) == keys or
            (set(row) == keys | {"kind"} and row["kind"] == "external_repository")
            or (set(row) == keys | {"issue_key"} and matches(HEX,row["issue_key"])))
            and matches(HEX,row["repo"]) and matches(HEX,row["identity"])
            and matches(TOKEN,row["token"])
            and row["state"] in (("reserved","busy","replayed","released") if decision
                                 else ("pending","terminal")))
    return row


def batch(rows, *, decision=False):
    require(type(rows) is list and len(rows) <= MAX_BATCH)
    for row in rows:
        entry(row, decision=decision)
    require(len({r["identity"] for r in rows}) == len(rows))
    return rows


def node_exchange(host,req,*,registrations=None,runner=subprocess.run):
    """Only called from the fixed trusted SSH receiver, never public federation."""
    require(matches(NODE,host) and req.get("node")==host and matches(TOKEN,req.get("epoch")))
    op=req.get("operation")
    require(op in OPS and set(req)==OPS[op])
    if op=="agentops_coordination_apply":
        batch(req["decisions"],decision=True)
    from .mcp_installed_providers import discover_installed_providers
    from .mcp_node_providers import _registration
    reg=_registration(discover_installed_providers() if registrations is None else registrations,"agentops")
    base=Path.home()/".local/share/gway-agent-ops"
    # Accept the managed current entrypoint only when it resolves to the
    # exact revision declared in the trusted provider manifest. Launch the
    # immutable sibling, never the moving alias.
    require(type(reg.revision) is str and re.fullmatch(r"[0-9a-f]{40}",reg.revision) is not None)
    expected=base/"releases"/reg.revision/"bin"/"agent-mcp"
    registered=Path(reg.executable)
    require(registered in (expected,base/"current/bin/agent-mcp"))
    require(expected.resolve(strict=True)==expected and registered.resolve(strict=True)==expected)
    require(expected.is_file() and not expected.is_symlink() and os.access(expected,os.X_OK))
    exe=expected.with_name("agent")
    require(exe.is_file() and not exe.is_symlink() and os.access(exe,os.X_OK))
    if op in ("agentops_receipt_query","agentops_receipt_apply"):
        from .agentops_producer_receipts import validate_wire
        validate_wire(req)
        data={k:v for k,v in req.items() if k not in ("node","request_id","operation")}
        data["operation"]="receipt-query" if op.endswith("query") else "receipt-apply"
    else:
        data={"operation":"snapshot" if op.endswith("snapshot") else "apply","epoch":req["epoch"]}
        if op.endswith("apply"):
            data["decisions"]=req["decisions"]
    result=runner([str(exe),"coordination-exchange"],input=json.dumps(data),
                  text=True,capture_output=True,check=False,timeout=8,cwd="/",
                  env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
    require(result.returncode==0 and len(result.stdout)<=32768)
    result=json.loads(result.stdout)
    require(type(result) is dict and result.get("epoch")==req["epoch"] and result.get("node")==host)
    return result
