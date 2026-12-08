#!/usr/bin/env python3
"""Physical slot bootstrap and ordinary package convergence.

Never initialize over a legacy or ambiguous installation. Existing legacy
adoption uses the coordinator and requires the verified prior revision.
No service credentials or identity policy are provisioned here.
"""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import release_slots as s
import release_slot_maintenance as m

BOOT=".slot-bootstrap.json"
SCRIPTS=Path(__file__).parent

def load(name,file):
    spec=importlib.util.spec_from_file_location(name,SCRIPTS/file)
    obj=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj

node=load("bootstrap_node","install-package-archive.py")
watch=load("bootstrap_watch","stage-mcp-runtime.py")

def write(root,data):
    fd,tmp=tempfile.mkstemp(prefix=".slot-bootstrap-",dir=root)
    try:
        with os.fdopen(fd,"w") as stream:
            json.dump(data,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,root/BOOT)
        s.sync_dir(root)
    finally:
        Path(tmp).unlink(missing_ok=True)

def bootstrap(root,source,kind,revision):
    store=s.Slots(root)
    m.require_independent()
    deployment=root/(".package-install.lock" if kind=="node" else ".runtime-transition.lock")
    fd=os.open(deployment,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        s._safe(deployment)
        if deployment.stat().st_mode&0o077:
            raise PermissionError("unsafe bootstrap lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        entry=m.entry_lock(root)
        try:
            path=root/BOOT
            alias=root/"gway_remote"
            if not os.path.lexists(path):
                if any(os.path.lexists(root/name) for name in ("current","previous","releases",".package-releases",
                    node.LEGACY,".executor-identity-transition.json",".slot-maintenance.json",".slot-adoption.json",".executor-update.json",
                    ".runtime-transition.json",s.JOURNAL,s.STAGING,s.BUILD,".slot-control",m.BLOCK,m.VERIFY_BLOCK)):
                    raise RuntimeError("not a fresh slot installation")
                if os.path.lexists(alias):
                    raise RuntimeError("existing package requires adoption")
                consumers=m.snapshot(root)
                if any(v["active"] for v in consumers["states"].values()):
                    raise RuntimeError("fresh bootstrap requires inactive managed consumers")
                record={"kind":kind,"revision":revision,"token":secrets.token_hex(16),"consumers":consumers}
                write(root,record)
            else:
                s._safe(path)
                if path.stat().st_mode&0o077 or path.stat().st_size>262144:
                    raise PermissionError("unsafe bootstrap journal")
                record=json.loads(path.read_bytes())
                if record["kind"]!=kind or record["revision"]!=revision or not s.TOKEN.fullmatch(record["token"]):
                    raise RuntimeError("bootstrap recovery identity mismatch")
            token=record["token"]
            consumers=record["consumers"]
            m.stop_consumers(root,consumers)
            state=store.state()
            if state["current"] is None and state[s.STAGING] is None:
                if kind=="node":
                    if subprocess.check_output(["git","-C",str(source),"rev-parse","HEAD"],text=True).strip()!=revision:
                        raise RuntimeError("checkout changed")
                    node.stage_slot_candidate(source,root)
                else:
                    watch.stage_slot_candidate(source,revision,root)
            if store.journal() is None and store.state()["current"] is None:
                store.prepare(token)
            if store.journal() is not None:
                if store.journal()["token"]!=token:
                    raise RuntimeError("bootstrap journal ownership mismatch")
                if store.journal()["phase"] in ("prepared","switching"):
                    store.select(token,candidate=True,quiescent=lambda _:m.require_quiescence(root,consumers))
            selected=s.inspect(root/"current")
            if selected is None or selected["revision"]!=revision or store.state()["previous"] is not None:
                raise RuntimeError("bootstrap selection mismatch")
            if kind=="node":
                subprocess.run(["/usr/bin/python3","-B","-I","-c",
                    "import sys;sys.path.insert(0,sys.argv[1]);import gway_remote.__main__",
                    str(root/"current")],check=True,timeout=15,capture_output=True)
                if not os.path.lexists(alias):
                    alias.symlink_to("current/gway_remote")
                    s.sync_dir(root)
                if not alias.is_symlink() or os.readlink(alias)!="current/gway_remote":
                    raise RuntimeError("unexpected bootstrap alias")
            else:
                subprocess.run(["/usr/bin/python3","-I",str(root/"current/run.py"),"--check"],
                               check=True,timeout=15,capture_output=True)
            if store.journal() is not None:
                store.finish(token,verified=lambda evidence:evidence==selected,
                    retired_unused=lambda _:m.require_quiescence(root,consumers))
            if store.state()!={"current":selected,"previous":None,s.STAGING:None}:
                raise RuntimeError("bootstrap layout incomplete")
            m.restore_consumers(root,consumers)
            path.unlink()
            s.sync_dir(root)
            return {"changed":True,"revision":revision,"sha256":selected["manifest"]}
        finally:
            os.close(entry)
    finally:
        os.close(fd)

def converge(root,source,kind,revision,legacy_revision=None):
    store=s.Slots(root)
    m.require_independent()
    if os.path.lexists(root/BOOT) or (not os.path.lexists(root/"current")
            and not os.path.lexists(root/"gway_remote")):
        return bootstrap(root,source,kind,revision)
    pending=root/".slot-maintenance.json"
    if os.path.lexists(pending):
        # Ordinary convergence must never guess an interrupted transaction.
        raise RuntimeError("pending maintenance; recover with original token")
    if not (root/"current").is_symlink() and (root/"current/.slot-manifest.json").is_file():
        current=s.inspect(root/"current")
        if current["revision"]==revision:
            # A no-op still verifies the stable entrypoint inventory.
            m.inventory(root)
            if kind=="watchtower":
                subprocess.run(["/usr/bin/python3","-I",str(root/"current/run.py"),"--check"],
                               check=True,capture_output=True,timeout=15)
            if kind=="node":
                alias=root/"gway_remote"
                if not alias.is_symlink() or os.readlink(alias)!="current/gway_remote":
                    raise RuntimeError("invalid installed compatibility alias")
            if any(os.path.lexists(root/n) for n in (s.JOURNAL,s.BUILD,s.STAGING,m.BLOCK,m.VERIFY_BLOCK,".slot-adoption.json",".slot-control")):
                raise RuntimeError("unfinished physical slot transaction")
            return {"changed":False,"revision":revision,"sha256":current["manifest"]}
    if kind=="node" and not (root/"current/.slot-manifest.json").is_file() and not legacy_revision:
        raise RuntimeError("legacy node adoption requires exact prior installed commit")
    token=secrets.token_hex(16)
    args=[sys.executable,str(SCRIPTS/"slot-maintenance.py"),"--kind",kind,"--root",str(root),
          "--source",str(source),"--operation","apply","--token",token,"--revision",revision]
    if legacy_revision:
        args+=["--legacy-revision",legacy_revision]
    # Preserve the token in operator-visible error diagnostics, no secrets.
    try:
        result=subprocess.run(args,capture_output=True,text=True,timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("slot convergence timed out; recovery token "+token) from exc
    if result.returncode:
        raise RuntimeError("slot convergence failed; recovery token "+token+"\n"+result.stderr[-2000:])
    layout=json.loads(result.stdout)
    return {"changed":True,"revision":revision,"sha256":layout["current"]["manifest"]}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind",choices=("node","watchtower"),required=True)
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--legacy-revision")
    args=parser.parse_args()
    if os.geteuid()!=0:
        parser.error("root required")
    revision=subprocess.check_output(["git","-C",str(args.source),"rev-parse","--verify","HEAD^{commit}"],text=True).strip()
    if not s.REVISION.fullmatch(revision) or (args.legacy_revision and not s.REVISION.fullmatch(args.legacy_revision)):
        parser.error("exact revisions required")
    print(json.dumps(converge(args.root,args.source,args.kind,revision,args.legacy_revision),sort_keys=True))

if __name__=="__main__":
    main()
