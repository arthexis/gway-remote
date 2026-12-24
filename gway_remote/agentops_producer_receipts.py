"""Narrow operator-delegated receipt observations on existing pinned SSH.

No bearer issuance, public RPC, generic provider call or deployment launch.
A root-provisioned grant identifies one watch and one existing principal.
The source node cannot choose its principal, producer, target, or request.
"""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess

from .agentops_coordination import TOKEN,HEX,NODE,matches,require
from .watchtower_exec_transport import pinned_transport,_digest
from .mcp_provider_transport import ProviderTransport
from .mcp_deployment_resolver import normalize_application

CONFIG=Path("/etc/gway-mcp/agentops-producer-receipts.json")
SHA=re.compile(r"[a-f0-9]{40}\Z")
PRINCIPAL=re.compile(r"[a-f0-9]{24}\Z")
REPO=re.compile(r"[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}\Z")
MAX_GRANTS=4


def digest(spec):
    return hashlib.sha256(json.dumps(spec,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _spec(spec):
    require(type(spec) is dict and matches(REPO,spec.get("repository")))
    require(all(part not in (".","..") for part in spec["repository"].split("/")))
    kind=spec.get("kind")
    if kind=="ansible":
        require(set(spec)=={"kind","repository","application","request_id","revision"}
                and normalize_application(spec["application"])==spec["application"]
                and matches(TOKEN,spec["request_id"]) and matches(SHA,spec["revision"]))
    elif kind=="render":
        require(set(spec)=={"kind","repository","job_id","midi_sha256"}
                and matches(TOKEN,spec["job_id"]) and matches(HEX,spec["midi_sha256"]))
    else:
        raise ValueError("invalid_producer_receipt_spec")
    return spec


def _terminal(result):
    require(type(result) is dict)
    if set(result)=={"application","request_id","revision","state","exit_code"}:
        require(normalize_application(result["application"])==result["application"]
                and matches(TOKEN,result["request_id"]) and matches(SHA,result["revision"])
                and result["state"] in ("succeeded","failed"))
        code=result["exit_code"]
        require((result["state"]=="succeeded" and type(code) is int and code==0)
                or (result["state"]=="failed" and (code is None or type(code) is int and code!=0)))
    else:
        require(set(result)=={"job_id","midi_sha256","state"}
                and matches(TOKEN,result["job_id"]) and matches(HEX,result["midi_sha256"])
                and result["state"] in ("succeeded","failed","cancelled"))
    return result


def validate_wire(req):
    require(matches(TOKEN,req.get("watch_id")) and matches(HEX,req.get("spec_digest")))
    if req["operation"]=="agentops_receipt_apply":
        _terminal(req["receipt"])


def _time(value):
    require(type(value) is str and len(value)<=40)
    result=datetime.fromisoformat(value.replace("Z","+00:00"))
    require(result.tzinfo is not None)
    return result


def grants(data,epoch,members):
    require(type(data) is dict and set(data)=={"schema","epoch","grants"}
            and type(data["schema"]) is int and data["schema"]==1 and data["epoch"]==epoch
            and type(data["grants"]) is list and len(data["grants"])<=MAX_GRANTS)
    seen=set()
    for row in data["grants"]:
        require(type(row) is dict and type(row.get("spec")) is dict)
        spec=_spec(row["spec"])
        fields={"source","target","watch_id","principal","spec","expires_at"}
        if spec["kind"]=="render":
            fields.add("render_key")
        require(set(row)==fields and row["source"] in members and matches(NODE,row["target"])
                and matches(TOKEN,row["watch_id"]) and matches(PRINCIPAL,row["principal"]))
        require((row["source"],row["watch_id"]) not in seen)
        seen.add((row["source"],row["watch_id"]))
        _time(row["expires_at"])
        if spec["kind"]=="render":
            require(matches(TOKEN,row["render_key"]))
            job=hashlib.sha256((row["principal"]+":"+row["render_key"]).encode()).hexdigest()[:32]
            require(job==spec["job_id"])
    return data["grants"]


def load(path,epoch,members):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_mode&0o077==0
                and info.st_nlink==1 and info.st_size<=16384)
        raw=stream.read(16385)
    require(len(raw)<=16384)
    return grants(json.loads(raw),epoch,members)


def _source(service,grant,epoch,receipt=None):
    node=grant["source"]
    operation="agentops_receipt_query" if receipt is None else "agentops_receipt_apply"
    rid=secrets.token_hex(16)
    payload={"operation":operation,"node":node,"request_id":rid,"epoch":epoch,
             "watch_id":grant["watch_id"],"spec_digest":digest(grant["spec"])}
    if receipt is not None:
        payload["receipt"]=_terminal(receipt)
    validate_wire(payload)
    service._current_eligibility(node)
    response=pinned_transport(service.relay.transport,node).invoke(payload)
    require(type(response) is dict and set(response)=={"node","request_id","result"}
            and response["node"]==node and response["request_id"]==rid)
    result=response["result"]
    base={k:payload[k] for k in ("node","epoch","watch_id","spec_digest")}
    require(type(result) is dict and all(result.get(k)==v for k,v in base.items()))
    if result.get("state")=="terminal":
        require(set(result)==set(base)|{"state"})
        return "terminal"
    require(receipt is None and result.get("state")=="pending"
            and set(result)==set(base)|{"state","spec"} and result["spec"]==grant["spec"])
    return "pending"


def _ansible(service,grant):
    spec=grant["spec"]
    principal,node=grant["principal"],grant["target"]
    service._current_eligibility(node)
    row=service._owned(principal,spec["request_id"])
    pinned=pinned_transport(service.relay.transport,node)
    binding="deployment:"+json.dumps([spec["application"],spec["revision"]],separators=(",",":"))
    require(row["node"]==node and row["principal"]==principal and row["command"]==binding
            and row["host_key_sha256"]==pinned.node.host_key_sha256
            and row["command_sha256"]==_digest(node,binding,principal,pinned.node.host_key_sha256))
    rid=spec["request_id"]
    response=pinned.invoke({"operation":"deployment_status","node":node,
                            "request_id":rid,"application":spec["application"]})
    require(type(response) is dict and response.get("node")==node
            and response.get("request_id")==rid and type(response.get("result")) is dict)
    result=response["result"]
    expected={k:spec[k] for k in ("application","request_id","revision")}
    require(all(result.get(k)==v for k,v in expected.items())
            and matches(HEX,result.get("declaration_sha256")))
    state=result.get("state")
    require(state in ("accepted","running","uncertain","succeeded","failed"))
    if state not in ("succeeded","failed"):
        require(row["state"] not in ("succeeded","failed","cancelled","timed_out"))
        return None
    require(row["state"] not in ("succeeded","failed","cancelled","timed_out") or row["state"]==state)
    _time(result["finished_at"])
    # Do not call deployment(status=True): that also sends notices and changes
    # ledger state. This path only reads the exact previously authorized receipt.
    return _terminal({**expected,"state":state,"exit_code":result["exit_code"]})


def _render(service,grant):
    node=grant["target"]
    spec=grant["spec"]
    service._current_eligibility(node)
    result=ProviderTransport(service.relay.transport).invoke_principal(node,
        {"provider":"aeon_score","tool":"status","arguments":{"key":grant["render_key"]}},
        trusted_scope="read",verified_principal=grant["principal"])
    require(type(result) is dict and result.get("key")==grant["render_key"]
            and result.get("job")==spec["job_id"] and result.get("midi_sha256")==spec["midi_sha256"])
    if result.get("state") not in ("succeeded","failed","cancelled"):
        return None
    return _terminal({"job_id":spec["job_id"],"midi_sha256":spec["midi_sha256"],"state":result["state"]})


def poll(service,epoch,members,data,*,clock=lambda:datetime.now(timezone.utc)):
    rows=grants(data,epoch,members)
    out={"observed":0,"terminal":0,"unavailable":0}
    for grant in rows:
        if _time(grant["expires_at"])<=clock():
            continue
        try:
            if _source(service,grant,epoch)=="terminal":
                continue
            out["observed"]+=1
            result=_ansible(service,grant) if grant["spec"]["kind"]=="ansible" else _render(service,grant)
            if result is not None and _time(grant["expires_at"])>clock():
                require(_source(service,grant,epoch,result)=="terminal")
                out["terminal"]+=1
        except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError):
            out["unavailable"]+=1
    return out


def poll_configured(service,epoch,members,*,path=CONFIG):
    try:
        rows=load(path,epoch,members)
        if rows is None:
            return None
        return poll(service,epoch,members,{"schema":1,"epoch":epoch,"grants":rows})
    except (OSError,ValueError,RuntimeError,KeyError,TypeError):
        return {"state":"unavailable"}
