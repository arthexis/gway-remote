#!/usr/bin/env python3
"""Build the slot consumer inventory from managed unit definitions, not processes.

Only units in the product namespace which reference the rotating root, and
their activation triggers, are included. Explicit additional supported units
must be supplied by their provisioning role. No service state is changed.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import re
import release_slots as s
import release_slot_maintenance as m

PROPERTIES="LoadState,ExecStart,ExecStartPre,ExecStartPost,ExecStop,ExecReload,Environment,WorkingDirectory,Triggers"

def candidates(prefix):
    names=set()
    for command in ("list-unit-files","list-units"):
        args=[*prefix,command,"--no-legend","--no-pager","gway-*","agentops-*"]
        if command=="list-units":
            args.append("--all")
        for line in m.systemctl(*args).splitlines():
            fields=line.split()
            if fields and m.UNIT_NAME.fullmatch(fields[0]):
                names.add(fields[0])
    if len(names)>256:
        raise RuntimeError("managed unit inventory exceeds bound")
    return names

def discover(root,prefix=(),extra=()):
    names=candidates(prefix)|set(extra)
    if any(not m.UNIT_NAME.fullmatch(name) for name in names):
        raise ValueError("unsupported managed unit")
    properties={}
    selected=set(extra)
    for name in sorted(names):
        raw=m.systemctl(*prefix,"show",name,"--property="+PROPERTIES)
        data=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
        if data.get("LoadState")!="loaded":
            if name in extra:
                raise RuntimeError("required managed unit missing: "+name)
            continue
        properties[name]=data
        # No environment or command values leave this function.
        if any(str(root)+"/" in value or re.search(re.escape(str(root))+r"(?:[ ;\x22]|$)",value)
               for key,value in data.items() if key not in ("LoadState","Triggers")):
            selected.add(name)
    # Include reverse activation edges, e.g. a timer whose service
    # imports from the rotating root.
    changed=True
    while changed:
        before=len(selected)
        for name,data in properties.items():
            targets=set(data.get("Triggers","").split())
            if targets&selected:
                selected.add(name)
            if name in selected:
                selected.update(targets&properties.keys())
        changed=len(selected)!=before
    return sorted(selected)

def publish(root,document):
    path=root/m.INVENTORY
    raw=(json.dumps(document,sort_keys=True)+"\n").encode()
    if os.path.lexists(path):
        s._safe(path)
        if path.read_bytes()==raw:
            return False
    fd,tmp=tempfile.mkstemp(prefix=".slot-inventory-",dir=root)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(raw)
            os.fchmod(stream.fileno(),0o644)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
        s.sync_dir(root)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return True

def provision(root,kind,users=(),extra=()):
    s.Slots(root)
    m.require_independent()
    # Stable lock must never be replaced. Serialize against the coordinator
    # with its original root deployment lock, including inventory updates.
    import fcntl
    lock=root/(".package-install.lock" if kind=="node" else ".runtime-transition.lock")
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        s._safe(lock)
        if lock.stat().st_mode&0o077:
            raise PermissionError("unsafe deployment lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if any(os.path.lexists(root/name) for name in (".slot-maintenance.json",".slot-adoption.json",s.JOURNAL,s.STAGING,s.BUILD,".slot-bootstrap.json",m.BLOCK,m.VERIFY_BLOCK)):
            raise RuntimeError("pending slot transaction; recover with original inventory")
        entry=root/m.ENTRY_LOCK
        if not os.path.lexists(entry):
            m._sync_marker(entry)
            entry.chmod(0o644)
            s.sync_dir(root)
        s._safe(entry)
        if (entry.stat().st_mode&0o777)!=0o644:
            raise PermissionError("unsafe stable entry lock mode")
        guard=m.entry_lock(root)
        try:
            system=discover(root,extra=extra)
            per_user={}
            import pwd
            for user in sorted(set(users)):
                if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}",user) or pwd.getpwnam(user).pw_uid==0:
                    raise ValueError("invalid managed account")
                names=discover(root,("--user","--machine="+user+"@.host"))
                if names:
                    per_user[user]=names
            launchers=[]
            launcher=root/"scripts/slot-entry.py"
            if kind=="node" and os.path.lexists(launcher):
                s._safe(launcher)
                launchers.append(str(launcher))
            document={"version":1,"units":system,"user_units":per_user,"entrypoints":launchers}
            # Explicitly refuse a legacy direct-module relay. A separate
            # provisioning handoff must close its existing sessions first.
            relay=Path("/etc/ssh/sshd_config.d/40-gway-exec-relay.conf")
            if kind=="node" and os.path.lexists(relay):
                s._safe(relay)
                expected="/usr/bin/python3 -I "+str(launcher)+" "+str(root)
                if expected not in relay.read_text() or str(launcher) not in launchers:
                    raise RuntimeError("existing SSH relay requires guarded handoff")
            return {"changed":publish(root,document),"units":len(system),"user_units":sum(map(len,per_user.values()))}
        finally:
            os.close(guard)
    finally:
        os.close(fd)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--kind",choices=("node","watchtower"),required=True)
    parser.add_argument("--user",action="append",default=[])
    parser.add_argument("--unit",action="append",default=[])
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("root required")
    print(json.dumps(provision(args.root,args.kind,args.user,args.unit),sort_keys=True))

if __name__=="__main__":
    main()
