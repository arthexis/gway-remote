"""Non-destructive adoption of legacy release aliases into physical slots.

Caller holds the deployment fence and excludes consumers. Legacy targets
are copied, never removed. Only the known compatibility aliases change.
No service or ledger actions are performed here.
"""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

# Loaded by the script adapters from the reviewed checkout.
import release_slots as s

JOURNAL=".slot-adoption.json"
PENDING={"current":".adopt-current","previous":".adopt-previous"}


def read(root):
    path=root/JOURNAL
    if not os.path.lexists(path):
        return None
    s._safe(path)
    if path.stat().st_mode&0o077 or path.stat().st_size>16384:
        raise PermissionError("unsafe adoption journal")
    data=json.loads(path.read_bytes())
    if (type(data) is not dict or set(data)!={"token","kind","entries","alias"}
            or not isinstance(data["token"],str) or not s.TOKEN.fullmatch(data["token"])
            or data["kind"] not in ("node","watchtower")
            or type(data["entries"]) is not dict or "current" not in data["entries"]
            or not set(data["entries"])<={"current","previous"}):
        raise ValueError("invalid adoption journal")
    for name,entry in data["entries"].items():
        if (type(entry) is not dict or set(entry)!={"old","identity","source"}
                or not isinstance(entry["old"],str)
                or type(entry["identity"]) is not dict
                or set(entry["identity"])!={"revision","manifest"}
                or not s.REVISION.fullmatch(entry["identity"]["revision"])
                or not re.fullmatch("[0-9a-f]{64}",entry["identity"]["manifest"])
                or not isinstance(entry["source"],str)):
            raise ValueError("invalid adoption entry")
        if data["kind"]=="watchtower":
            if not re.fullmatch("releases/[0-9a-f]{40}",entry["old"]) or entry["source"]!=entry["old"]:
                raise ValueError("invalid legacy runtime path")
        elif name!="current" or not re.fullmatch(r"\.package-releases/[0-9a-f]{64}/gway_remote",entry["old"]) or entry["source"]!=entry["old"]:
            raise ValueError("invalid legacy package path")
    if data["alias"]!=(data["entries"]["current"]["old"] if data["kind"]=="node" else None):
        raise ValueError("invalid legacy alias")
    return data


def write(root,data):
    fd,name=tempfile.mkstemp(prefix=".adopt-journal-",dir=root)
    tmp=Path(name)
    try:
        with os.fdopen(fd,"w") as stream:
            json.dump(data,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,root/JOURNAL)
        s.sync_dir(root)
    finally:
        tmp.unlink(missing_ok=True)


def legacy_link(root,name,pattern):
    path=root/name
    if not path.is_symlink() or not re.fullmatch(pattern,os.readlink(path)):
        raise ValueError("unrecognized legacy alias: "+name)
    relative=os.readlink(path)
    for parent in (root/relative).parents:
        if parent==root:
            break
        s._safe(parent,True)
    s._safe(root/relative,True)
    return relative


def adopt(root,kind,token,builders,*,quiescent):
    """Publish copies prepared by validated archive adapters.

    builders: mapping slot -> (revision, builder) for each selected legacy
    revision. Callers must verify source provenance before construction.
    Reopening an interrupted adoption needs the same token; no new copy
    or blind exchange is performed after a journal has been written.
    """
    root=Path(root)
    store=s.Slots(root)
    if kind not in ("node","watchtower") or not s.TOKEN.fullmatch(token):
        raise ValueError("invalid adoption kind/token")
    with store.lock():
        if store.journal() is not None or any(os.path.lexists(root/x) for x in (s.STAGING,s.BUILD)):
            raise RuntimeError("unfinished slot update")
        if quiescent(token) is not True:
            raise RuntimeError("owned gate and consumer quiescence required")
        record=read(root)
        if record is None:
            if kind=="watchtower":
                old={"current":legacy_link(root,"current",r"releases/[0-9a-f]{40}")}
                if os.path.lexists(root/"previous"):
                    old["previous"]=legacy_link(root,"previous",r"releases/[0-9a-f]{40}")
                if len(set(old.values()))!=len(old):
                    raise RuntimeError("duplicate legacy aliases need explicit review")
            else:
                old={"current":legacy_link(root,"gway_remote",r"\.package-releases/[0-9a-f]{64}/gway_remote")}
                if any(os.path.lexists(root/n) for n in ("current","previous")):
                    raise RuntimeError("existing node slots need explicit review")
            if set(builders)!=set(old):
                raise ValueError("legacy source selection mismatch")
            entries={}
            for name,(revision,builder) in builders.items():
                pending=root/PENDING[name]
                if os.path.lexists(pending):
                    raise RuntimeError("unfinished adoption build; inspect before retry")
                pending.mkdir(mode=0o755)
                builder(root/old[name],pending)
                s.seal(pending,revision)
                entries[name]={"old":old[name],"source":old[name],"identity":s.inspect(pending)}
            record={"token":token,"kind":kind,"entries":entries,
                    "alias":old["current"] if kind=="node" else None}
            write(root,record)
        if record["token"]!=token or record["kind"]!=kind:
            raise RuntimeError("adoption ownership mismatch")
        for name,entry in record["entries"].items():
            old=root/entry["source"]
            s._safe(old,True)
            live,pending=root/name,root/PENDING[name]
            if quiescent(token) is not True:
                raise RuntimeError("consumer quiescence lost before adoption")
            if live.is_symlink():
                if kind!="watchtower" or os.readlink(live)!=entry["old"] or s.inspect(pending)!=entry["identity"]:
                    raise RuntimeError("legacy alias changed")
                s.exchange(live,pending)
            elif not os.path.lexists(live):
                if kind!="node" or s.inspect(pending)!=entry["identity"]:
                    raise RuntimeError("missing adoption candidate")
                pending.rename(live)
                s.sync_dir(root)
            if s.inspect(live)!=entry["identity"]:
                raise RuntimeError("adopted identity mismatch")
            if os.path.lexists(pending):
                if not pending.is_symlink() or os.readlink(pending)!=entry["old"]:
                    raise RuntimeError("unexpected adoption artifact")
                pending.unlink()  # only a redundant symlink; target retained
                s.sync_dir(root)
        if kind=="node":
            alias=root/"gway_remote"
            if not alias.is_symlink() or os.readlink(alias) not in (record["alias"],"current/gway_remote"):
                raise RuntimeError("node compatibility alias changed")
            if os.readlink(alias)!="current/gway_remote":
                pending=root/".adopt-alias"
                if os.path.lexists(pending):
                    if not pending.is_symlink() or os.readlink(pending)!="current/gway_remote":
                        raise RuntimeError("unrecognized pending alias")
                else:
                    pending.symlink_to("current/gway_remote")
                if quiescent(token) is not True:
                    raise RuntimeError("consumer quiescence lost before alias replacement")
                os.replace(pending,alias)
                s.sync_dir(root)
        s.sync_dir(root)
        (root/JOURNAL).unlink()
        s.sync_dir(root)
        return {name:entry["identity"] for name,entry in record["entries"].items()}
