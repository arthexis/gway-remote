"""Root-console satellite enrollment and pin review. No remote mutation API."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import fcntl
from contextlib import contextmanager

STAGING_ROOT = Path("/var/lib/gway-remote/watchtower")
ROOT_UID = 0

from .satellite_plan import NODE, validate_plan
from .host_trust import verified_host_identity
from .node_inspection import snapshot_from_path
from .watchtower_relay_public_key import _config_nodes, export_public_key
from .watchtower_exec_service import CONFIG

def approved_plan(path, node):
    if os.geteuid() != 0 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PermissionError("trusted root console required")
    fd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=ROOT_UID or st.st_mode&0o022 or st.st_size>4096:
            raise PermissionError("untrusted satellite plan")
        plan=json.loads(f.read(4097))
    validate_plan(node,plan)
    if export_public_key("gway-001")["public_key"]!=plan["relay_public_key"]:
        raise ValueError("relay identity differs from approved Watchtower transport")
    if input("Type REGISTER gway-003 to approve pinned satellite plan: ")!="REGISTER gway-003":
        raise PermissionError("satellite registration not approved")
    return plan

def session(ledger, session_id):
    if not isinstance(session_id,str) or not re.fullmatch("[a-f0-9]{32}",session_id):
        raise ValueError("invalid session identifier")
    with ledger._connect() as db:
        row=db.execute("""
            SELECT s.device,s.consumed_at,s.revoked_at,s.expires_at,p.plan_json,
              CASE WHEN d.state='active' AND o.state='committed' AND o.token_hash=i.token_hash
                AND o.device=d.device AND o.public_key=d.public_key AND o.address=d.address
                AND i.consumed_at IS NOT NULL AND i.revoked_at IS NULL AND h.state='active'
                AND h.wireguard_identity=d.public_key AND h.operation_id=d.operation_id
              THEN 1 ELSE 0 END AS bound
            FROM satellite_bootstrap_plans p JOIN bootstrap_sessions s ON s.id=p.session_id
            JOIN invitations i ON i.id=s.invitation_id
            LEFT JOIN devices d ON d.device=s.device
            LEFT JOIN operations o ON o.id=d.operation_id
            LEFT JOIN host_identities h ON h.device=d.device
            WHERE s.id=?""",(session_id,)).fetchone()
    if row is None:
        raise ValueError("unknown satellite session")
    plan=json.loads(row["plan_json"])
    validate_plan(row["device"],plan)
    return row,plan

def status(ledger, session_id):
    row,plan=session(ledger,session_id)
    result={"session":session_id,"node":NODE,"revisions":plan["revisions"],
            "agentops_repository_plan":plan["agentops_repositories"],
            "enrollment_acknowledged":bool(row["consumed_at"] and not row["revoked_at"]),
            "attested_enrollment":False}
    if result["enrollment_acknowledged"] and row["bound"]:
        try:
            address,identity=verified_host_identity(snapshot_from_path(ledger.path),NODE,{NODE})
            result.update(address=address,wireguard_identity=identity["wireguard_identity"],host_public_key=identity["host_key"],enrollment_binding=identity["enrollment_binding"])
            result["attested_enrollment"]=True
        except ValueError:
            pass
    return result

def pin_preview(ledger, session_id, *, config=CONFIG):
    row,plan=session(ledger,session_id)
    if not row["consumed_at"] or row["revoked_at"] or not row["bound"]:
        raise PermissionError("completed attested session required")
    address,identity=verified_host_identity(snapshot_from_path(ledger.path),NODE,{NODE})
    entries=_config_nodes(config)
    before=Path(config).read_bytes()
    if export_public_key("gway-001",config=config)["public_key"]!=plan["relay_public_key"]:
        raise ValueError("relay key changed")
    if _config_nodes(config)!=entries or Path(config).read_bytes()!=before:
        raise ValueError("configuration changed during review")
    if len({x["node"] for x in entries})!=len(entries) or any(x["ssh_host_alias"]!=x["node"] for x in entries):
        raise ValueError("invalid existing route inventory")
    source=next((x for x in entries if x["node"]=="gway-001"),None)
    if source is None:
        raise ValueError("approved relay source missing")
    key=identity["host_key"]
    entry={"node":NODE,"address":address,"ssh_host_alias":NODE,
        "known_hosts":str(Path(source["known_hosts"]).with_name("known_hosts.gway-003")),
        "identity_file":source["identity_file"],"host_key_sha256":hashlib.sha256(base64.b64decode(key.split()[1])).hexdigest(),"remote_user":"gway-relay"}
    existing=[x for x in entries if x["node"]==NODE]
    if (existing and existing!=[entry]) or any(x["node"]!=NODE and (x["address"]==address or x["ssh_host_alias"]==NODE or x["known_hosts"]==entry["known_hosts"]) for x in entries):
        raise ValueError("existing route conflicts; no rotation")
    candidate={"enabled":True,"nodes":entries if existing else entries+[entry]}
    if len(candidate["nodes"])>32 or len(json.dumps(candidate,indent=2).encode())+1>4096:
        raise ValueError("configuration capacity exceeded")
    return {"session":session_id,"node":NODE,"known_hosts_line":NODE+" "+key+"\n",
        "execute_config":candidate,
        "current_config_sha256":hashlib.sha256(before).hexdigest(),"activation_authorized":False}

def trusted_parents(path, owners=(0,)):
    for parent in path.parents:
        st=parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in owners or st.st_mode&0o022:
            raise PermissionError("unsafe staging parent")

@contextmanager
def pin_lock():
    trusted_parents(CONFIG, (ROOT_UID,))
    fd=os.open(CONFIG.with_name(".satellite-pin.lock"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"r+") as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=ROOT_UID or info.st_nlink!=1 or info.st_mode&0o077:
            raise PermissionError("unsafe pin lock")
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield

def stage_pin(ledger, session_id, directory):
    """Prepare immutable candidate files; no live config edit or restart."""
    if os.geteuid()!=0 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PermissionError("trusted root console required")
    preview=pin_preview(ledger,session_id,config=CONFIG)
    if input("Type STAGE PIN gway-003: ")!="STAGE PIN gway-003":
        raise PermissionError("pin staging not approved")
    path=Path(directory)
    if path.parent!=STAGING_ROOT or path.name!="satellite-"+session_id:
        raise ValueError("staging path must match session")
    with pin_lock():
        if pin_preview(ledger,session_id,config=CONFIG)!=preview:
            raise ValueError("review changed")
        trusted_parents(path,(ROOT_UID,))
        path.mkdir(mode=0o700,exist_ok=True)
        st=path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=ROOT_UID or st.st_mode&0o077:
            raise PermissionError("unsafe staging directory")
        from .satellite_provision import atomic, read_private
        for name,data in (("pin-review.json",json.dumps(preview,sort_keys=True,indent=2).encode()+b"\n"),
                          ("known_hosts",preview["known_hosts_line"].encode()),
                          ("execute.json",json.dumps(preview["execute_config"],indent=2).encode()+b"\n")):
            dest=path/name
            if os.path.lexists(dest):
                if read_private(dest)!=data:raise ValueError("staged evidence differs")
            else:atomic(dest,data)
    return {"session":session_id,"staged":True,"activation_authorized":False}

def apply_pin(ledger, session_id):
    """Explicit local publication of an already-reviewed addition, no restart."""
    if os.geteuid()!=0 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PermissionError("trusted root console required")
    from .satellite_provision import atomic, read_private
    import tempfile
    import fcntl
    if not isinstance(session_id,str) or not re.fullmatch("[a-f0-9]{32}",session_id):
        raise ValueError("invalid session")
    path=STAGING_ROOT/("satellite-"+session_id)
    st=path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=ROOT_UID or st.st_mode&0o077:
        raise PermissionError("unsafe staging directory")
    trusted_parents(path,(ROOT_UID,))
    review=json.loads(read_private(path/"pin-review.json"))
    candidate=read_private(path/"execute.json")
    line=read_private(path/"known_hosts")
    if review["session"]!=session_id or json.loads(candidate)!=review["execute_config"] or line!=review["known_hosts_line"].encode():
        raise ValueError("staged plan mismatch")
    if input("Type APPLY PIN gway-003: ")!="APPLY PIN gway-003":
        raise PermissionError("pin publication not approved")
    with pin_lock():
        before=CONFIG.read_bytes()
        fresh=pin_preview(ledger,session_id,config=CONFIG)
        if fresh["known_hosts_line"]!=review["known_hosts_line"] or fresh["execute_config"]!=review["execute_config"]:
            raise ValueError("attestation or route changed")
        if before!=candidate and fresh["current_config_sha256"]!=review["current_config_sha256"]:
            raise ValueError("configuration changed since staging")
        entry=next(x for x in fresh["execute_config"]["nodes"] if x["node"]==NODE)
        dest=Path(entry["known_hosts"])
        source=Path(entry["identity_file"])
        owner=source.lstat()
        if not dest.is_absolute() or dest.name!="known_hosts.gway-003":
            raise ValueError("invalid dedicated pin path")
        trusted_parents(dest,(ROOT_UID,owner.st_uid))
        if os.path.lexists(dest):
            st=dest.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=owner.st_uid or st.st_mode&0o077 or dest.read_bytes()!=line:
                raise ValueError("existing pin differs; no rotation")
        else:
            with tempfile.NamedTemporaryFile(dir=dest.parent) as f:
                f.write(line);f.flush();os.fchown(f.fileno(),owner.st_uid,owner.st_gid);os.fsync(f.fileno())
                os.link(f.name,dest)
                dfd=os.open(dest.parent,os.O_DIRECTORY)
                try:os.fsync(dfd)
                finally:os.close(dfd)
        if before!=candidate:
            old=path/"execute.before.json"
            if os.path.lexists(old) and read_private(old)!=before:
                raise ValueError("previous backup differs")
            if not old.exists():atomic(old,before)
            if CONFIG.read_bytes()!=before:raise ValueError("configuration changed")
            metadata=CONFIG.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid!=ROOT_UID or metadata.st_mode&0o022 or metadata.st_nlink!=1:
                raise PermissionError('unsafe execute configuration')
            atomic(CONFIG,candidate,metadata=metadata)
        receipt={"session":session_id,"pin_published":True,"config_sha256":hashlib.sha256(candidate).hexdigest(),"gateway_restarted":False}
        atomic(path/"pin-applied.json",json.dumps(receipt,sort_keys=True).encode())
        return receipt

def grant(ledger, session_id):
    """Explicit eligibility only; command authority remains unchanged."""
    if os.geteuid()!=0 or not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PermissionError("trusted root console required")
    from .watchtower_exec_eligibility import set_eligibility
    from .node_registry_inventory import LEDGER
    if ledger.path.resolve()!=Path(LEDGER).resolve():
        raise PermissionError("must use authoritative ledger")
    with pin_lock():
        preview=pin_preview(ledger,session_id,config=CONFIG)
        from .satellite_provision import read_private
        path=STAGING_ROOT/("satellite-"+session_id)
        trusted_parents(path,(ROOT_UID,))
        st=path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=ROOT_UID or st.st_mode&0o077:
            raise PermissionError("unsafe staging directory")
        applied=json.loads(read_private(path/"pin-applied.json"))
        if applied.get("session")!=session_id or applied.get("pin_published") is not True or applied.get("config_sha256")!=preview["current_config_sha256"]:
            raise PermissionError("pin publication receipt missing or stale")
        if json.loads(CONFIG.read_text())!=preview["execute_config"]:
            raise PermissionError("reviewed route not installed")
        entry=next(x for x in preview["execute_config"]["nodes"] if x["node"]==NODE)
        p=Path(entry["known_hosts"]);st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=Path(entry["identity_file"]).lstat().st_uid or st.st_mode&0o077 or p.read_text()!=preview["known_hosts_line"]:
            raise PermissionError("pin not installed")
        if input("After relay and gateway review, type GRANT gway-003: ")!="GRANT gway-003":
            raise PermissionError("eligibility not approved")
        if pin_preview(ledger,session_id,config=CONFIG)!=preview:
            raise ValueError("enrollment or configuration changed")
        if p.is_symlink() or p.read_text()!=preview["known_hosts_line"]:
            raise ValueError("pin changed during approval")
        result=set_eligibility(NODE,True,ledger=ledger.path,expected_host_key=" ".join(preview["known_hosts_line"].split()[1:]),expected_session=session_id)
        # Existing periodic inventory refresh owns reachability; do not reset other nodes.
        return {**result,"session":session_id,"requires_live_verification":True,"inventory_refresh_pending":True}
