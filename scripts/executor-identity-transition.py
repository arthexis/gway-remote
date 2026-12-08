#!/usr/bin/env python3
"""Conservative, root-operated two-ledger identity cutover.

Only empty ledgers can switch automatically. A retired account stays fenced
to reject late calls which authenticated before the identity changed.
History migration and repeated cross-identity switches require a separately
reviewed procedure. Never delete a ledger or gate to force progress.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

from gway_remote.node_exec_identity import selected_user, validated_account

JOURNAL = ".executor-identity-transition.json"
LOCK = ".package-install.lock"

HELPER = """
import sys,os,json
sys.path.insert(0,sys.argv.pop(1))
from gway_remote.node_exec_identity import validated_account,state_dir
from gway_remote.node_exec_worker import Jobs,require_account
from gway_remote.node_exec_update_gate import units_drained
user,op,token=sys.argv[1:]
if os.geteuid()!=validated_account(user).pw_uid:
    raise PermissionError("identity helper account mismatch")
jobs=Jobs(state_dir(user)/"jobs.sqlite3")
if op=="inspect":
    if not jobs.identity_history_empty():
        raise RuntimeError("identity ledger has retained receipts; migration required")
elif op=="freeze":
    jobs.freeze_empty_identity(token)
elif op=="status":
    if not jobs.identity_transition_status(token)["empty_identity_ledger"]:
        raise RuntimeError("identity ledger has retained receipts")
elif op=="units":
    require_account(user)
    if not units_drained():
        raise RuntimeError("identity units are not drained")
elif op=="thaw":
    require_account(user)
    if not units_drained():
        raise RuntimeError("identity units are not drained")
    jobs.thaw_admission(token)
else:
    raise ValueError("invalid identity transition operation")
"""


class Transition:
    def __init__(self,root):
        self.root=Path(root)
        self.path=self.root/JOURNAL
        self.expected_uid=0

    def sync(self):
        fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)

    def read(self):
        try:
            fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        with os.fdopen(fd) as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=self.expected_uid or info.st_mode&0o077 or info.st_size>4096:
                raise PermissionError("unsafe identity transition journal")
            data=json.load(stream)
        if (type(data) is not dict or set(data)!={"previous","target","token","phase","selected"}
                or data["phase"] not in ("pending","complete","rolled_back")
                or not isinstance(data["token"],str) or not re.fullmatch("[0-9a-f]{32}",data["token"])
                or data["selected"] not in (data["previous"],data["target"])
                or data["previous"]==data["target"]):
            raise ValueError("invalid identity transition journal")
        for user in (data["previous"],data["target"]):
            validated_account(user)
        return data

    def write(self,record,*,initial=False):
        if initial:
            fd=os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            tmp=self.path
        else:
            fd,name=tempfile.mkstemp(prefix=".identity-transition-",dir=self.root)
            tmp=Path(name)
        try:
            with os.fdopen(fd,"w") as stream:
                json.dump(record,stream,sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            if not initial:
                os.replace(tmp,self.path)
            self.sync()
        finally:
            if not initial:
                tmp.unlink(missing_ok=True)

    def call(self,user,op,token):
        validated_account(user)
        subprocess.run(["/usr/bin/sudo","-n","-H","-u",user,
            "/usr/bin/python3","-I","-c",HELPER,str(self.root),user,op,token],
            cwd="/",check=True,capture_output=True,timeout=15)

    def begin(self,target):
        previous=selected_user()
        validated_account(target)
        prior=self.read()
        if prior is not None:
            if prior["phase"]!="pending" and previous==target==prior["selected"]:
                return "unchanged"
            raise RuntimeError("identity transition journal exists; explicit operator review required")
        if previous==target:
            return "unchanged"
        if os.path.lexists(self.root/".executor-update.json"):
            raise RuntimeError("unfinished package transition")
        token=secrets.token_hex(16)
        # Advisory rejection avoids leaving a journal on a known nonempty
        # ledger. The authoritative check is still atomic with each freeze.
        self.call(previous,"inspect",token)
        self.call(target,"inspect",token)
        record={"previous":previous,"target":target,"token":token,
                "phase":"pending","selected":previous}
        # Persist ownership before touching either ledger. An uncertain helper
        # exit cannot be retried with a different token or forgotten.
        self.write(record,initial=True)
        self.resume(token)
        return token

    def resume(self,token):
        # Only repeat idempotent fence acquisition, never an execution or a
        # policy change. The original identity must still be selected.
        record=self.read()
        if (record is None or record["phase"]!="pending" or record["token"]!=token
                or selected_user()!=record["previous"]):
            raise RuntimeError("identity freeze recovery ownership mismatch")
        previous,target=record["previous"],record["target"]
        self.call(previous,"freeze",token)
        self.call(target,"freeze",token)
        self.call(previous,"status",token)
        self.call(target,"status",token)
        self.call(previous,"units",token)

    def finish(self,token,*,rollback=False):
        record=self.read()
        if record is None or record["phase"]!="pending" or record["token"]!=token:
            raise RuntimeError("identity transition ownership mismatch")
        selected=record["previous"] if rollback else record["target"]
        if selected_user()!=selected:
            raise RuntimeError("selected identity does not match verified transition")
        # Verify both fences before reopening only the active account.
        for user in (record["previous"],record["target"]):
            self.call(user,"status",token)
        self.call(selected,"units",token)
        self.call(selected,"thaw",token)
        record.update(phase="rolled_back" if rollback else "complete",selected=selected)
        self.write(record)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path("/opt/gway-remote"))
    parser.add_argument("operation",choices=("begin","resume","finish","rollback"))
    parser.add_argument("value")
    args=parser.parse_args()
    if os.geteuid()!=0:
        raise PermissionError("root required")
    root=args.root
    info=root.lstat()
    if not root.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
        raise PermissionError("unsafe installation root")
    fd=os.open(root/LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:
            raise PermissionError("unsafe package lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        transition=Transition(root)
        if args.operation=="begin":
            print(transition.begin(args.value))
        elif args.operation=="resume":
            transition.resume(args.value)
            print("frozen")
        else:
            transition.finish(args.value,rollback=args.operation=="rollback")
            print("verified")
    finally:
        os.close(fd)


if __name__=="__main__":
    main()
