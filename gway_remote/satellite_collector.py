"""Collector-local, explicitly approved fresh source onboarding (no reload)."""
import json
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import sys
import tomllib
from .satellite_plan import NODE, COLLECTOR
from .satellite_provision import atomic, read_private, require

CONFIG=Path("/etc/ocpp-reports/collector.toml")
WAREHOUSE=Path("/var/lib/ocpp-reports/warehouse.sqlite")
ROOT=Path("/var/lib/gway-satellite-collector")
ROOT_UID=0

def sources(raw):
    d=tomllib.loads(raw.decode())
    require(set(d)=={"sources"} and type(d["sources"]) is dict and
            all(isinstance(k,str) and k.strip() and isinstance(v,str) and v.strip() for k,v in d["sources"].items()),"invalid collector config")
    return d["sources"]

def candidate(raw, token):
    before=sources(raw)
    require(NODE not in before and token not in before.values() and re.fullmatch("[A-Za-z0-9_-]{40,128}",token),"existing source or invalid token")
    out=raw+(b"" if raw.endswith(b"\n") else b"\n")+(NODE+" = "+json.dumps(token)+"\n").encode()
    require(sources(out)=={**before,NODE:token},"unrecognized TOML layout")
    return out

def no_history(path):
    require(path.is_file() and not path.is_symlink(),"authoritative warehouse required")
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        require("collector_cursors" in names and "collector_receipts" in names,"collector schema required")
        for name in names:
            q='"'+name.replace('"','""')+'"'
            cols=[r[1] for r in db.execute("PRAGMA table_info("+q+")")]
            if "source_id" in cols:
                require(not db.execute("SELECT 1 FROM "+q+" WHERE source_id=? LIMIT 1",(NODE,)).fetchone(),"source history requires reconciliation")

def main():
    os.umask(0o077)
    try:
        require(os.geteuid()==0 and socket.gethostname()=="ocpp-abb-1" and sys.stdin.isatty() and sys.stdout.isatty(),"trusted collector console required")
        require(len(sys.argv)==3 and sys.argv[1] in ("stage","apply") and re.fullmatch("[a-f0-9]{32}",sys.argv[2]),"usage: stage|apply SESSION")
        phase,session=sys.argv[1:]
        require(input("Type "+phase.upper()+" COLLECTOR gway-003: ")==phase.upper()+" COLLECTOR gway-003","not approved")
        print(json.dumps(transaction(phase,session)))
    except (OSError,ValueError,KeyError,sqlite3.Error):
        raise SystemExit("Collector onboarding blocked; reconcile protected staging") from None
def transaction(phase, session):
    require(phase in ("stage","apply") and re.fullmatch("[a-f0-9]{32}",session),"invalid operation")
    ROOT.mkdir(mode=0o700,exist_ok=True)
    st=ROOT.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==ROOT_UID and not st.st_mode&0o077,"unsafe staging directory")
    fd=os.open(ROOT/"lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"r+") as handle:
        info=os.fstat(handle.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid==ROOT_UID and info.st_nlink==1 and not info.st_mode&0o077,"unsafe collector lock")
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        # Other config writers must be excluded by the operator maintenance window.
        meta=CONFIG.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid==ROOT_UID and meta.st_nlink==1 and stat.S_IMODE(meta.st_mode) in (0o600,0o640),"unsafe config")
        no_history(WAREHOUSE)
        path=ROOT/session
        if phase=="apply":
            require(path.is_dir() and not path.is_symlink(),"stage first")
        for child in ROOT.iterdir():
            if child==path or child.name=="lock":continue
            require(not re.fullmatch("[a-f0-9]{32}",child.name),"another satellite source staging exists; reconcile first")
        for d in (ROOT,path):
            st=d.lstat() if d==ROOT else None
            if d!=ROOT:
                d.mkdir(mode=0o700,exist_ok=True);st=d.lstat()
            require(stat.S_ISDIR(st.st_mode) and st.st_uid==ROOT_UID and not st.st_mode&0o077,"unsafe staging directory")
        old=CONFIG.read_bytes()
        if phase=="stage" and not any(os.path.lexists(path/n) for n in ("before.toml","candidate.toml","forwarder.toml")):
            token=secrets.token_urlsafe(32)
            after=candidate(old,token)
            atomic(path/"before.toml",old)
            atomic(path/"candidate.toml",after)
            atomic(path/"forwarder.toml",("[forwarder]\nsource_id = \""+NODE+"\"\nendpoint = \""+COLLECTOR+"\"\ntoken = "+json.dumps(token)+"\n").encode())
        before=read_private(path/"before.toml");after=read_private(path/"candidate.toml")
        token=sources(after)[NODE]
        require(candidate(before,token)==after,"staged credentials changed")
        forward=read_private(path/"forwarder.toml")
        from .satellite_provision import validate_forwarder
        validate_forwarder(forward,{"collector":COLLECTOR})
        require(tomllib.loads(forward.decode())["forwarder"]["token"]==token,"token mismatch")
        require(old in (before,after),"collector config changed")
        if phase=="apply":
            staged=json.loads(read_private(path/"stage.json"))
            require(staged.get("session")==session and staged.get("source")==NODE and staged.get("phase")=="stage"
                    and staged.get("config_sha256")==hashlib.sha256(after).hexdigest(),"unreviewed staged candidate")
        if phase=="apply" and old!=after:
            no_history(WAREHOUSE)
            require(CONFIG.read_bytes()==before,"collector config changed")
            atomic(CONFIG,after,metadata=meta)
        receipt={"session":session,"source":NODE,"phase":phase,"reload_required":True,"credential_path":str(path/"forwarder.toml"),"config_sha256":hashlib.sha256(after).hexdigest()}
        atomic(path/(phase+".json"),json.dumps(receipt,sort_keys=True).encode())
        return receipt
if __name__=="__main__":main()
