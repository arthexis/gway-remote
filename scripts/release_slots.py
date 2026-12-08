"""Two physical release slots; Linux-only, isolated transaction primitive.

The caller owns service/executor quiescence and ledger gates. This module
never stops a service, changes an identity, or opens a ledger. Stable
directory names are not revision evidence. Only verified manifests are.
"""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import fcntl
from contextlib import contextmanager

CURRENT="current"
PREVIOUS="previous"
STAGING=".slot-staging"
BUILD=".slot-build"
JOURNAL=".slot-transition.json"
LOCK=".slot-transition.lock"
MANIFEST=".slot-manifest.json"
REVISION=re.compile("[0-9a-f]{40}")
TOKEN=re.compile("[0-9a-f]{32}")


def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exchange(a,b):
    # No non-atomic fallback: both names always exist or the operation fails.
    libc=ctypes.CDLL(None,use_errno=True)
    try:
        rename=libc.renameat2
    except AttributeError:
        raise RuntimeError("atomic directory exchange unavailable") from None
    rename.argtypes=(ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint)
    rename.restype=ctypes.c_int
    if rename(-100,os.fsencode(a),-100,os.fsencode(b),2)!=0:
        err=ctypes.get_errno()
        raise OSError(err,os.strerror(err))
    sync_dir(a.parent)


def _safe(path, directory=False):
    info=path.lstat()
    kind=stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o022:
        raise PermissionError("unsafe slot member: "+str(path))
    if not directory and info.st_nlink!=1:
        raise PermissionError("linked slot file refused")


def _tree(root, *, sync=False):
    _safe(root,True)
    entries={}
    dirs=[root]
    def fail(error):
        raise error
    for base,subdirs,files in os.walk(root,followlinks=False,onerror=fail):
        base=Path(base)
        for name in subdirs:
            p=base/name
            _safe(p,True)
            dirs.append(p)
        for name in files:
            p=base/name
            _safe(p)
            key=str(p.relative_to(root))
            if key!=MANIFEST:
                with p.open("rb") as stream:
                    digest=hashlib.sha256()
                    while chunk:=stream.read(65536):
                        digest.update(chunk)
                    entries[key]=digest.hexdigest()
                    if sync:
                        os.fsync(stream.fileno())
    if sync:
        for p in sorted(dirs,key=lambda p:len(p.parts),reverse=True):
            sync_dir(p)
    return entries


def seal(root,revision):
    if not REVISION.fullmatch(revision):
        raise ValueError("exact commit required")
    entries=_tree(root,sync=True)
    if not entries or os.path.lexists(root/MANIFEST):
        raise ValueError("unsealed nonempty candidate required")
    data=json.dumps({"revision":revision,"files":entries},sort_keys=True,separators=(",",":")).encode()
    with (root/MANIFEST).open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    sync_dir(root)
    return hashlib.sha256(data).hexdigest()


def inspect(root):
    if not os.path.lexists(root):
        return None
    _safe(root,True)
    _safe(root/MANIFEST)
    raw=(root/MANIFEST).read_bytes()
    record=json.loads(raw)
    if (type(record) is not dict or set(record)!={"revision","files"}
            or not isinstance(record["revision"],str) or not REVISION.fullmatch(record["revision"])
            or record["files"]!=_tree(root)):
        raise ValueError("slot manifest mismatch")
    return {"revision":record["revision"],"manifest":hashlib.sha256(raw).hexdigest()}


class Slots:
    def __init__(self,root):
        self.root=Path(root)
        if not self.root.is_absolute() or any(p.is_symlink() for p in (self.root,*self.root.parents)):
            raise PermissionError("unsafe slot root")
        _safe(self.root,True)

    @contextmanager
    def lock(self):
        fd=os.open(self.root/LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
                raise PermissionError("unsafe slot lock")
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def state(self):
        return {name:inspect(self.root/name) for name in (CURRENT,PREVIOUS,STAGING)}

    def journal(self):
        path=self.root/JOURNAL
        if not os.path.lexists(path):
            return None
        _safe(path)
        if path.stat().st_mode&0o077 or path.stat().st_size>4096:
            raise PermissionError("unsafe slot journal")
        record=json.loads(path.read_bytes())
        if (type(record) is not dict or set(record)!={"token","kind","before","phase","selected","retired_inode"}
                or not isinstance(record["token"],str) or not TOKEN.fullmatch(record["token"])
                or record["kind"] not in ("update","rollback")
                or record["phase"] not in ("prepared","switching","verified","committed")
                or record["selected"] not in (None,"original","candidate")
                or (record["retired_inode"] is not None and (type(record["retired_inode"]) is not list
                    or len(record["retired_inode"])!=2 or any(type(x) is not int or x<0 for x in record["retired_inode"])))
                or type(record["before"]) is not dict
                or set(record["before"])!={CURRENT,PREVIOUS,STAGING}):
            raise ValueError("invalid slot journal")
        for entry in record["before"].values():
            if entry is not None and (type(entry) is not dict or set(entry)!={"revision","manifest"}
                    or not isinstance(entry["revision"],str) or not REVISION.fullmatch(entry["revision"])
                    or not isinstance(entry["manifest"],str) or not re.fullmatch("[0-9a-f]{64}",entry["manifest"])):
                raise ValueError("invalid slot identity")
        return record

    def write(self,record):
        fd,name=tempfile.mkstemp(prefix=".slot-journal-",dir=self.root)
        path=Path(name)
        try:
            with os.fdopen(fd,"w") as stream:
                json.dump(record,stream,sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path,self.root/JOURNAL)
            sync_dir(self.root)
        finally:
            path.unlink(missing_ok=True)

    def stage(self,revision,builder):
        """Stage exactly one candidate. Never overwrite a legacy layout."""
        with self.lock():
            if self.journal() is not None:
                raise RuntimeError("unfinished slot transition")
            state=self.state()
            if state[CURRENT] is None and state[PREVIOUS] is not None:
                raise RuntimeError("missing current slot")
            if state[STAGING] is not None or os.path.lexists(self.root/BUILD):
                raise RuntimeError("staging already exists; inspect before recovery")
            build=self.root/BUILD
            build.mkdir(mode=0o755)
            try:
                builder(build)
                _tree(build)  # reject unsafe members before chmod
                for directory in [build,*[p for p in build.rglob("*") if p.is_dir()]]:
                    directory.chmod(0o755)
                seal(build,revision)
                candidate=inspect(build)
                if candidate in (state[CURRENT],state[PREVIOUS]):
                    shutil.rmtree(build)
                    sync_dir(self.root)
                    return candidate
                build.rename(self.root/STAGING)
                sync_dir(self.root)
                return candidate
            except Exception:
                # Preserve failed build for explicit inspection. No live
                # slot or prior installation is deleted on staging failure.
                raise

    def prepare(self,token,*,rollback=False):
        if not TOKEN.fullmatch(token):
            raise ValueError("exact token required")
        with self.lock():
            record=self.journal()
            if record is not None:
                if record["token"]!=token:
                    raise RuntimeError("slot journal ownership mismatch")
                if record["kind"]!=("rollback" if rollback else "update"):
                    raise RuntimeError("slot transition kind mismatch")
                return record
            before=self.state()
            if rollback:
                if before[CURRENT] is None or before[PREVIOUS] is None or before[STAGING] is not None:
                    raise RuntimeError("rollback requires exactly two complete slots")
            elif before[STAGING] is None:
                raise RuntimeError("no staged candidate")
            if before[CURRENT] is None and before[PREVIOUS] is not None:
                raise RuntimeError("missing current slot")
            ids=[r["manifest"] for r in before.values() if r is not None]
            if len(set(ids))!=len(ids):
                raise RuntimeError("ambiguous duplicate slot identities")
            record={"token":token,"kind":"rollback" if rollback else "update",
                    "before":before,"phase":"prepared","selected":None,"retired_inode":None}
            self.write(record)
            return record

    def _owned(self,token):
        record=self.journal()
        if record is None or record["token"]!=token:
            raise RuntimeError("slot journal ownership mismatch")
        return record

    @staticmethod
    def _swapped(record):
        state=dict(record["before"])
        other=PREVIOUS if record["kind"]=="rollback" else STAGING
        state[CURRENT],state[other]=state[other],state[CURRENT]
        return state

    def _exchange(self,other,state):
        a,b=self.root/CURRENT,self.root/other
        if state[CURRENT] is None:
            b.rename(a)
            sync_dir(self.root)
        elif state[other] is None:
            a.rename(b)
            sync_dir(self.root)
        else:
            exchange(a,b)

    def select(self,token,*,candidate,quiescent):
        """Requires caller's live owned fence AND process-quiescence evidence."""
        with self.lock():
            record=self._owned(token)
            if record["phase"] not in ("prepared","switching"):
                raise RuntimeError("selection already verified")
            if quiescent(token) is not True:
                raise RuntimeError("owned gate and quiescence required")
            before,after=record["before"],self._swapped(record)
            actual=self.state()
            if actual not in (before,after):
                raise RuntimeError("slot layout differs from journal")
            wanted=after if candidate else before
            record.update(phase="switching",selected="candidate" if candidate else "original")
            self.write(record)  # durable intent before rename/exchange
            if actual!=wanted:
                if quiescent(token) is not True:
                    raise RuntimeError("consumer quiescence lost before exchange")
                self._exchange(PREVIOUS if record["kind"]=="rollback" else STAGING,actual)
            sync_dir(self.root)
            if self.state()!=wanted:
                raise RuntimeError("slot selection not proven")
            return wanted[CURRENT]

    def finish(self,token,*,verified,retired_unused):
        """Commit chosen layout. Caller verifies service revision and old paths unused.

        No thaw here: caller retains its own durable gate/recovery journal
        until this physical transaction has completed and been verified.
        """
        with self.lock():
            record=self._owned(token)
            if record["selected"] is None:
                raise RuntimeError("no selected revision")
            chosen=self._swapped(record) if record["selected"]=="candidate" else record["before"]
            if chosen[CURRENT] is None or verified(chosen[CURRENT]) is not True:
                raise RuntimeError("selected revision not verified")
            if retired_unused(token) is not True:
                raise RuntimeError("owned gate and retired slot quiescence required")
            final=dict(chosen)
            if record["kind"]=="update" and record["selected"]=="candidate":
                final[PREVIOUS]=chosen[STAGING]
                final[STAGING]=chosen[PREVIOUS]
            completed=dict(final)
            completed[STAGING]=None
            actual=self.state() if record["phase"]!="committed" else None
            if record["phase"]=="switching":
                if actual!=chosen:
                    raise RuntimeError("slot selection differs from journal")
                record["phase"]="verified"
                self.write(record)
            elif record["phase"] not in ("verified","committed"):
                raise RuntimeError("slot verification phase mismatch")
            if record["phase"]=="verified":
                # The old previous is not discarded until the candidate
                # has passed verification. Recover by comparing manifests,
                # not by blindly replaying a directory exchange.
                if actual not in (chosen,final):
                    raise RuntimeError("slot finalization differs from journal")
                if actual!=completed and retired_unused(token) is not True:
                    raise RuntimeError("retired slot still in use")
                if actual==chosen and final!=chosen:
                    if retired_unused(token) is not True:
                        raise RuntimeError("consumer quiescence lost before backup rotation")
                    a,b=self.root/PREVIOUS,self.root/STAGING
                    if chosen[STAGING] is None:
                        if chosen[PREVIOUS] is not None:
                            a.rename(b)
                            sync_dir(self.root)
                    elif chosen[PREVIOUS] is None:
                        b.rename(a)
                        sync_dir(self.root)
                    else:
                        exchange(a,b)
                # Persist the final slot placement BEFORE removing the
                # temporary retired tree. Cleanup may be interrupted.
                actual=self.state()
                if actual!=final:
                    raise RuntimeError("slot finalization not proven")
                if actual[STAGING] is not None:
                    info=(self.root/STAGING).lstat()
                    record["retired_inode"]=[info.st_dev,info.st_ino]
                record["phase"]="committed"
                self.write(record)
            # A partially removed staging tree cannot be inspected against
            # its old manifest. The committed journal explicitly identifies
            # it as disposable. Never delete a current or previous directory.
            if inspect(self.root/CURRENT)!=completed[CURRENT] or inspect(self.root/PREVIOUS)!=completed[PREVIOUS]:
                raise RuntimeError("committed slot identity mismatch")
            path=self.root/STAGING
            if os.path.lexists(path):
                if retired_unused(token) is not True:
                    raise RuntimeError("retired slot still in use")
                _safe(path,True)
                info=path.lstat()
                if [info.st_dev,info.st_ino]!=record["retired_inode"]:
                    raise RuntimeError("retired slot inode differs from journal")
                shutil.rmtree(path)
                sync_dir(self.root)
            (self.root/JOURNAL).unlink()
            sync_dir(self.root)
            return completed
