#!/usr/bin/env python3
"""Two-slot coordinator for supported GWay consumers only.

No host rescue transition, unrelated service control or global process scan.
The supported consumer inventory and stable entry fences must be provisioned.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import release_slots as s
import release_slot_adoption as adoption
import release_slot_maintenance as maintenance

JOURNAL=".slot-maintenance.json"
CONTROL=".slot-control"
COMPLETION=".slot-completion.json"
PACKAGE="gway_remote"

def load(name,file):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(file))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

node=load("slot_node_installer","install-package-archive.py")
watch=load("slot_watchtower_stager","stage-mcp-runtime.py")


def archive(source,revision,*paths):
    exact=subprocess.check_output(["git","-C",str(source),"rev-parse","--verify",revision+"^{commit}"],text=True).strip()
    if exact!=revision:
        raise ValueError("exact commit required")
    return subprocess.check_output(["git","-C",str(source),"archive","--format=tar",revision,"--",*paths],timeout=30)


def build_package(source,revision,target):
    package=target/PACKAGE
    package.mkdir(mode=0o755)
    node._unpack(archive(source,revision,PACKAGE),package)


def copy_runtime(prefix,old,target,revision):
    # Existing legacy manifest is checked against every file before copying.
    watch.verify_release(prefix,revision)
    shutil.copytree(old,target,dirs_exist_ok=True)
    launcher=target/"run.py"
    original=launcher.read_text()
    # Add revision evidence without replacing the legacy launcher's dispatch.
    launcher.write_text(watch.SLOT_LAUNCHER[:-len(watch.LAUNCHER)]+original)
    manifest=target/"manifest.json"
    data=json.loads(manifest.read_text())
    data["sha256"]["run.py"]=hashlib.sha256(launcher.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data,sort_keys=True)+"\n")
    subprocess.run(["/usr/bin/python3","-I",str(launcher),"--check"],
                   check=True,timeout=15,capture_output=True)


def copy_node(source,revision,old,target):
    payload=archive(source,revision,PACKAGE)
    if old.parent.name!=hashlib.sha256(payload).hexdigest():
        raise ValueError("legacy archive digest does not match declared commit")
    package=target/PACKAGE
    package.mkdir(mode=0o755)
    node._unpack(payload,package)
    if s._tree(old)!=s._tree(package):
        raise ValueError("legacy package bytes differ from reviewed archive")


NODE_GATE = """
import sys,json
from gway_remote import node_exec_worker as w
from gway_remote.node_exec_identity import require_account,state_dir,selected_user
op,token=sys.argv[1:]
require_account()
path=state_dir(selected_user())/"jobs.sqlite3"
if not path.is_file() or path.is_symlink():
    raise RuntimeError("existing private executor ledger required")
jobs=w.Jobs(path)
if op=="freeze":
    jobs.freeze_admission(token)
if op=="drain":
    budget=jobs.drain_budget()
    jobs.drain_step(token)
with jobs.connection() as db:
    owner=db.execute("SELECT token FROM job_admission_gate").fetchone()
    if owner is not None and owner["token"]!=token:
        raise RuntimeError("executor freeze ownership mismatch")
    active=db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
    cleanup=db.execute("SELECT count(*) FROM job_cleanup").fetchone()[0]
    profiles=db.execute("SELECT count(*) FROM job_runtime_profile").fetchone()[0]
ready=not (active or cleanup or profiles)
if ready and op in ("drain","status","thaw"):
    from gway_remote.node_exec_update_gate import units_drained
    ready=units_drained()
if op=="drain" and owner is None:
    raise RuntimeError("executor fence ownership missing")
if op=="status" and (owner is None or not ready):
    raise RuntimeError("offline executor drain or legacy compatibility incomplete")
if op=="thaw" and owner is not None:
    if not ready:
        raise RuntimeError("executor not drained")
    jobs.thaw_admission(token)
    owner=None
print(json.dumps({"frozen":owner is not None,"ready":ready,
                  "budget_seconds":budget if op=="drain" else None}))
"""


class Coordinator:
    def __init__(self,root,kind,source):
        self.root=Path(root)
        self.kind=kind
        self.source=Path(source)
        self.store=s.Slots(self.root)
        self.path=self.root/JOURNAL
        self.control=self.root/CONTROL

    def read(self):
        s._safe(self.path)
        if self.path.stat().st_mode&0o077 or self.path.stat().st_size>262144:
            raise PermissionError("unsafe maintenance journal")
        r=json.loads(self.path.read_bytes())
        if (type(r) is not dict or set(r)!={"kind","token","revision","legacy_revision","helper","user",
                "phase","before","selected","auxiliary","control_inode","units","consumers","intent"}
                or r["kind"]!=self.kind or not s.TOKEN.fullmatch(r["token"])
                or not s.REVISION.fullmatch(r["revision"])
                or r["phase"] not in ("prepared","frozen","selected","verified","physical-complete","thawed")
                or (r["legacy_revision"] is not None and not s.REVISION.fullmatch(r["legacy_revision"]))):
            raise ValueError("invalid maintenance journal")
        return r

    def write(self,record,*,path=None):
        destination=path or self.path
        fd,name=tempfile.mkstemp(prefix=".maintenance-journal-",dir=self.root)
        path=Path(name)
        try:
            with os.fdopen(fd,"w") as stream:
                json.dump(record,stream,sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path,destination)
            s.sync_dir(self.root)
        finally:
            path.unlink(missing_ok=True)

    def user(self):
        return node.ExecutorGate(self.root).user if self.kind=="node" else "gway-mcp-gateway"

    def run_as(self,user,code,*args):
        return subprocess.check_output(["/usr/bin/sudo","-n","-H","-u",user,
            "/usr/bin/python3","-B","-I","-c","import sys;sys.path.insert(0,sys.argv.pop(1));"+code,
            *map(str,args)],cwd="/",text=True,timeout=15)

    def gate(self,r,operation):
        if self.user()!=r["user"] or s.inspect(self.control)!=r["helper"]:
            raise RuntimeError("maintenance helper/account changed")
        code=NODE_GATE if self.kind=="node" else "from gway_remote.watchtower_exec_update_gate import main;main()"
        report=json.loads(self.run_as(r["user"],code,self.control,operation,r["token"]))
        if self.kind=="watchtower" and report.get("auxiliary")!=r["auxiliary"]:
            raise RuntimeError("auxiliary membership changed")
        return report

    def ready(self,r,*,offline=True):
        if offline:
            maintenance.require_quiescence(self.root,r["consumers"])
        report=self.gate(r,"status")
        return report.get("ready") is True if self.kind=="node" else report.get("legacy_rollback_ready") is True

    def adopt(self,r):
        if os.path.lexists(self.root/adoption.JOURNAL):
            adoption.adopt(self.root,self.kind,r["token"],{},quiescent=lambda _:self.ready(r))
            return
        current=self.root/"current"
        if current.is_dir() and not current.is_symlink():
            s.inspect(current)
            return
        if self.kind=="node":
            revision=r["legacy_revision"]
            if revision is None:
                raise ValueError("exact installed legacy node commit required")
            builders={"current":(revision,lambda old,target:copy_node(self.source,revision,old,target))}
        else:
            builders={}
            for name in ("current","previous"):
                if os.path.lexists(self.root/name):
                    relative=adoption.legacy_link(self.root,name,r"releases/[0-9a-f]{40}")
                    rev=relative.split("/")[1]
                    builders[name]=(rev,lambda old,target,rev=rev:copy_runtime(self.root,old,target,rev))
        adoption.adopt(self.root,self.kind,r["token"],builders,quiescent=lambda _:self.ready(r))

    def begin(self,revision,token,legacy_revision):
        maintenance.require_independent()
        if os.path.lexists(self.path):
            raise RuntimeError("unfinished maintenance; use original token")
        for name in (".runtime-transition.json",".executor-update.json",
                     ".executor-identity-transition.json",adoption.JOURNAL,s.JOURNAL,s.BUILD,s.STAGING,CONTROL,
                     maintenance.BLOCK,maintenance.VERIFY_BLOCK):
            if os.path.lexists(self.root/name):
                raise RuntimeError("unfinished or conflicting transaction: "+name)
        if (self.root/"current/.slot-manifest.json").is_file() and s.inspect(self.root/"current")["revision"]==revision:
            raise RuntimeError("revision already selected; no maintenance started")
        consumers=maintenance.snapshot(self.root)
        self.control.mkdir(mode=0o755)
        self.control.chmod(0o755)
        build_package(self.source,revision,self.control)
        for p in self.control.rglob("*"):
            if p.is_dir():
                p.chmod(0o755)
        s.seal(self.control,revision)
        # A newer compatible installed slot must not be replaced as helper
        # simply because the requested target is older.
        version=maintenance.helper_capability(self.control,self.kind)
        if (self.root/"current/.slot-manifest.json").is_file():
            try:
                helper,evidence=maintenance.choose_helper(self.root,self.kind)
            except RuntimeError:
                helper=evidence=None
            if helper is not None and (version is None or maintenance.helper_capability(helper,self.kind)>=version):
                # This copy is temporary control code, not another release.
                shutil.rmtree(self.control)
                self.control.mkdir(mode=0o755)
                self.control.chmod(0o755)
                shutil.copytree(helper/PACKAGE,self.control/PACKAGE)
                s.seal(self.control,evidence["revision"])
                version=maintenance.helper_capability(self.control,self.kind)
        if version is None:
            raise RuntimeError("reviewed compatible gate helper required")
        helper=s.inspect(self.control)
        user=self.user()
        code=NODE_GATE if self.kind=="node" else "from gway_remote.watchtower_exec_update_gate import main;main()"
        owner=json.loads(self.run_as(user,code,self.control,"owner",token))
        if owner.get("frozen") is not False:
            raise RuntimeError("preexisting gate; explicit recovery required")
        inode=self.control.lstat()
        r={"kind":self.kind,"token":token,"revision":revision,"legacy_revision":legacy_revision,
           "helper":helper,"user":user,"phase":"prepared","before":None,"selected":None,
           "auxiliary":owner.get("auxiliary",[]),"control_inode":[inode.st_dev,inode.st_ino],
           "units":watch.snapshot_units(watch.UNIT_ROOT) if self.kind=="watchtower" else {},
           "consumers":consumers,"intent":"candidate"}
        self.write(r)
        return self.resume(token)

    def resume(self,token):
        maintenance.require_independent()
        r=self.owned(token)
        if r["phase"] not in ("prepared","frozen"):
            raise RuntimeError("selection already started; use select or finish")
        self.gate(r,"freeze")
        # Workers drain naturally; never cancel or replay an active request.
        if self.kind=="node":
            deadline=time.monotonic()+100
            while True:
                report=self.gate(r,"drain")
                if report.get("ready") is True:
                    break
                if time.monotonic()>=deadline:
                    raise RuntimeError("executor drain incomplete; original token required for recovery")
                time.sleep(min(1,max(0,deadline-time.monotonic())))
        maintenance.stop_consumers(self.root,r["consumers"])
        r["phase"]="frozen"
        self.write(r)
        self.adopt(r)
        return r

    def owned(self,token):
        r=self.read()
        if r["token"]!=token:
            raise RuntimeError("maintenance token mismatch")
        return r

    def select(self,token,*,restore=False):
        r=self.owned(token)
        if r["phase"] not in ("frozen","selected","verified") or (r["phase"]=="verified" and not restore):
            raise RuntimeError("maintenance not ready for selection")
        maintenance.stop_consumers(self.root,r["consumers"])
        if not self.ready(r):
            raise RuntimeError("owned gate not ready")
        if os.path.lexists(self.root/adoption.JOURNAL):
            raise RuntimeError("adoption incomplete")
        if r["before"] is None:
            if restore:
                raise RuntimeError("no candidate selected")
            state=self.store.state()
            target=r["revision"]
            if state["current"] and state["current"]["revision"]==target:
                raise RuntimeError("already selected; use a distinct target revision")
            if state["previous"] and state["previous"]["revision"]==target:
                self.store.prepare(token,rollback=True)
            else:
                if state[s.STAGING] is None:
                    if self.kind=="node":
                        actual=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
                        if actual!=target:
                            raise RuntimeError("reviewed checkout changed")
                        node.stage_slot_candidate(self.source,self.root)
                    else:
                        watch.stage_slot_candidate(self.source,target,self.root)
                if self.store.state()[s.STAGING]["revision"]!=target:
                    raise RuntimeError("staged revision mismatch")
                self.store.prepare(token)
            r["before"]=self.store.journal()
            self.write(r)
        record=self.store.journal()
        if record is None or record["token"]!=token or record["before"]!=r["before"]["before"]:
            raise RuntimeError("slot and maintenance journal disagree")
        r["intent"]="original" if restore else "candidate"
        self.write(r)
        selected=self.store.select(token,candidate=not restore,quiescent=lambda _:self.ready(r))
        r.update(phase="selected",selected=selected)
        self.write(r)
        if restore and self.kind=="watchtower":
            # Actual unit files are unchanged by this maintenance route.
            # Any incompatible runtime/unit combination fails verification.
            pass
        return selected

    def verify(self,token):
        r=self.owned(token)
        if r["phase"] not in ("selected","verified") or not self.ready(r,offline=False):
            raise RuntimeError("no owned selected runtime")
        if s.inspect(self.root/"current")!=r["selected"]:
            raise RuntimeError("current revision differs from journal")
        if self.kind=="node":
            maintenance.require_quiescence(self.root,r["consumers"])
        else:
            maintenance.restore_consumers(self.root,r["consumers"],verification=True)
        self.verify_runtime(r)
        r["phase"]="verified"
        self.write(r)
        return r["selected"]

    def verify_runtime(self,r):
        if self.kind=="node":
            actual=self.run_as(r["user"],
                "from gway_remote import node_exec_worker as w;w.require_account();print(w.__file__)",
                self.root/"current").strip()
            if Path(actual).resolve()!=self.root/"current/gway_remote/node_exec_worker.py":
                raise RuntimeError("node import revision not verified")
        else:
            if watch.snapshot_units(watch.UNIT_ROOT)!=r["units"]:
                raise RuntimeError("systemd unit bytes changed during maintenance")
            active={name for name in maintenance.VERIFY_UNITS
                    if r["consumers"]["states"][name]["active"]}
            # Static validation covers intentionally inactive services.
            subprocess.run(["/usr/bin/python3","-I",str(self.root/"current/run.py"),"--check"],
                           check=True,capture_output=True,timeout=15)
            watch.verify_processes(self.root,r["selected"]["revision"],watch.UNIT_ROOT,
                                   physical_slots=True,active_units=active)
            import urllib.request
            import urllib.error
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if "gway-mcp-gateway.service" in active:
                try:
                    with opener.open("http://127.0.0.1:19010/mcp",timeout=8):
                        raise RuntimeError("unexpected gateway response")
                except urllib.error.HTTPError as exc:
                    if exc.code!=405:
                        raise
            if "gway-mcp-link.service" in active:
                with opener.open("http://127.0.0.1:19012/.well-known/oauth-authorization-server",timeout=8) as response:
                    metadata=json.load(response)
                if (metadata.get("issuer")!="https://remote.arthexis.com"
                        or metadata.get("authorization_response_iss_parameter_supported") is not True
                        or "S256" not in metadata.get("code_challenge_methods_supported",[])):
                    raise RuntimeError("OAuth metadata not verified")

    def apply(self,token,revision=None,legacy_revision=None):
        """Advance one owned transaction; never guess an ambiguous selection."""
        if not os.path.lexists(self.path):
            receipt=self.root/COMPLETION
            if os.path.lexists(receipt):
                s._safe(receipt)
                if receipt.stat().st_mode&0o077 or receipt.stat().st_size>16384:
                    raise PermissionError("unsafe completion receipt")
                done=json.loads(receipt.read_bytes())
                if done["token"]==token:
                    if (revision is not None and revision!=done["revision"]) or self.store.state()!=done["layout"]:
                        raise RuntimeError("completed transaction identity mismatch")
                    if done["restored"]:
                        raise RuntimeError("candidate not selected; original restored")
                    return done["layout"]
            if revision is None:
                raise RuntimeError("new transaction requires exact revision")
            self.begin(revision,token,legacy_revision)
        r=self.owned(token)
        if revision is not None and revision!=r["revision"]:
            raise RuntimeError("maintenance revision mismatch")
        if r["phase"]=="prepared" or (r["phase"]=="frozen" and os.path.lexists(self.root/adoption.JOURNAL)):
            self.resume(token)
            r=self.owned(token)
        if r["phase"]=="frozen":
            # If physical preparation was interrupted before adoption
            # completed, reconcile the original journal first.
            if r["before"] is None and not os.path.lexists(self.root/"current/.slot-manifest.json"):
                self.resume(token)
            self.select(token,restore=r["intent"]=="original")
            r=self.owned(token)
        if r["phase"]=="selected":
            physical=self.store.journal()
            if physical is None:
                raise RuntimeError("missing physical selection journal")
            # The outer intent was durable before the exchange. Recover
            # lost ACK without choosing a different revision.
            if (physical["selected"]!=r["intent"] or s.inspect(self.root/"current")!=r["selected"]):
                self.select(token,restore=r["intent"]=="original")
            try:
                self.verify(token)
            except Exception:
                # Only verification failure can trigger rollback. No
                # fallback on ambiguous exchange, missing ownership, etc.
                r=self.owned(token)
                if r["intent"]!="candidate":
                    raise
                self.select(token,restore=True)
                self.verify(token)
                self.finish(token)
                raise RuntimeError("candidate verification failed; original restored")
        r=self.owned(token)
        restored=r["intent"]=="original"
        result=self.finish(token)
        if restored:
            raise RuntimeError("candidate not selected; original restored")
        return result

    def finish(self,token):
        maintenance.require_independent()
        r=self.owned(token)
        if r["phase"] not in ("verified","physical-complete","thawed"):
            raise RuntimeError("selected runtime not verified")
        if s.inspect(self.root/"current")!=r["selected"]:
            raise RuntimeError("current revision changed")
        if self.kind=="watchtower" and watch.snapshot_units(watch.UNIT_ROOT)!=r["units"]:
            raise RuntimeError("systemd unit bytes changed after verification")
        before=r["before"]
        chosen=dict(before["before"])
        candidate=r["selected"]!=chosen["current"]
        if candidate:
            chosen=self.store._swapped(before)
            if before["kind"]=="update":
                chosen["previous"]=chosen[s.STAGING]
        chosen[s.STAGING]=None
        if r["phase"]=="verified":
            maintenance.stop_consumers(self.root,r["consumers"])
            if not self.ready(r):
                raise RuntimeError("owned gate not ready")
            if self.store.journal() is not None:
                self.store.finish(token,verified=lambda evidence:evidence==r["selected"],
                                  retired_unused=lambda _:self.ready(r))
            if self.store.state()!=chosen:
                raise RuntimeError("physical completion not proven")
            r["phase"]="physical-complete"
            self.write(r)
        if self.store.state()!=chosen:
            raise RuntimeError("completed layout changed")
        if r["phase"]=="physical-complete":
            # Restart the selected services and verify their actual state
            # while durable admission remains closed. A failed restart
            # retains the journal and fence for explicit same-token recovery.
            maintenance.restore_consumers(self.root,r["consumers"])
            self.verify_runtime(r)
            owner=self.gate(r,"owner")
            if owner.get("frozen") is True:
                self.gate(r,"thaw")
            elif owner.get("frozen") is not False:
                raise RuntimeError("invalid gate ownership")
            r["phase"]="thawed"
            self.write(r)
        maintenance.restore_consumers(self.root,r["consumers"])
        if os.path.lexists(self.control):
            s._safe(self.control,True)
            info=self.control.lstat()
            if [info.st_dev,info.st_ino]!=r["control_inode"]:
                raise RuntimeError("control directory changed")
            shutil.rmtree(self.control)
            s.sync_dir(self.root)
        self.write({"token":token,"revision":r["revision"],"restored":r["intent"]=="original",
                    "layout":chosen},path=self.root/COMPLETION)
        self.path.unlink()
        s.sync_dir(self.root)
        return chosen


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind",choices=("node","watchtower"),required=True)
    parser.add_argument("--root",type=Path)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--operation",choices=("begin","resume","select","restore","verify","finish","apply"),required=True)
    parser.add_argument("--token",required=True)
    parser.add_argument("--revision")
    parser.add_argument("--legacy-revision")
    args=parser.parse_args()
    if os.geteuid()!=0 or not s.TOKEN.fullmatch(args.token):
        parser.error("root and exact maintenance token required")
    if args.operation=="begin" and (not args.revision or not s.REVISION.fullmatch(args.revision)):
        parser.error("exact target revision required")
    if args.legacy_revision and not s.REVISION.fullmatch(args.legacy_revision):
        parser.error("exact legacy revision required")
    args.root=args.root or Path("/opt/gway-remote" if args.kind=="node" else "/opt/gway-mcp")
    coordinator=Coordinator(args.root,args.kind,args.source)
    # Reuse the existing installer/deployment lock for every operation.
    import fcntl
    import stat
    name=".package-install.lock" if args.kind=="node" else ".runtime-transition.lock"
    fd=os.open(args.root/name,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:
            raise PermissionError("unsafe deployment lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        entry_fd=maintenance.entry_lock(args.root)
        if args.operation=="begin":
            result=coordinator.begin(args.revision,args.token,args.legacy_revision)
        elif args.operation=="apply":
            if args.revision is not None and not s.REVISION.fullmatch(args.revision):
                parser.error("exact target revision required")
            result=coordinator.apply(args.token,args.revision,args.legacy_revision)
        elif args.operation in ("select","restore"):
            result=coordinator.select(args.token,restore=args.operation=="restore")
        else:
            result=getattr(coordinator,args.operation)(args.token)
        print(json.dumps(result,sort_keys=True))
    finally:
        if "entry_fd" in locals():
            os.close(entry_fd)
        os.close(fd)

if __name__=="__main__":
    main()
