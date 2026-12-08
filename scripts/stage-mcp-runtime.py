#!/usr/bin/env python3
"""Stage an exact Git revision as an isolated MCP runtime; never activate it."""
import argparse
import base64
from contextlib import contextmanager
import fcntl
import stat
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

LAUNCHER = '''import importlib
from pathlib import Path
import os
import runpy
import sys
# Pin the actual interpreter argv to the immutable release before importing a service.
if len(sys.argv)>1 and sys.argv[1] in ('mcp_bearer_gateway','mcp_link_http'):
    pinned=str(Path(__file__).resolve())
    if sys.argv[0]!=pinned:
        os.execv(sys.executable,[sys.executable,'-I',pinned,*sys.argv[1:]])
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
modules = ("mcp_http", "mcp_bearer_gateway", "mcp_link_http", "periodic_execution_health", "agentops_coordination", "agentops_status_channel")
command = sys.argv.pop(1) if len(sys.argv) > 1 else ""
if command == "--check":
    for name in modules:
        importlib.import_module("gway_remote." + name)
    print("MCP runtime imports OK")
elif command in modules:
    runpy.run_module("gway_remote." + command, run_name="__main__")
elif command == "cli":
    runpy.run_module("gway_remote.__main__", run_name="__main__")
elif command == "node_inventory":
    runpy.run_module("gway_remote.node_registry_inventory", run_name="__main__")
elif command == "exec_eligibility":
    runpy.run_module("gway_remote.watchtower_exec_eligibility", run_name="__main__")
elif command == "android_provider":
    runpy.run_module("gway_remote.mcp_android", run_name="__main__")
elif command == "bearer":
    sys.argv.insert(1, "bearer")
    runpy.run_module("gway_remote.__main__", run_name="__main__")
else:
    raise SystemExit("Expected --check, bearer, android_provider or an MCP service module")
'''


# Physical slot names are stable, so the process itself must record the
# revision read from the sealed runtime BEFORE importing service code.
SLOT_LAUNCHER = '''import json
import os
from pathlib import Path
import sys
root=Path(__file__).resolve().parent
revision=json.loads((root/"manifest.json").read_text())["revision"]
services=("mcp_bearer_gateway","mcp_link_http")
if len(sys.argv)>1 and sys.argv[1] in services:
    os.execv(sys.executable,[sys.executable,"-I",str(root/"run.py"),
                             "--gway-release",revision,*sys.argv[1:]])
if len(sys.argv)>1 and sys.argv[1]=="--gway-release":
    if len(sys.argv)<4 or sys.argv[2]!=revision or sys.argv[3] not in services:
        raise SystemExit("Runtime revision marker mismatch")
    del sys.argv[1:3]
''' + LAUNCHER


JOURNAL = ".runtime-transition.json"
LOCK = ".runtime-transition.lock"
SHA = re.compile(r"[0-9a-f]{40}")
TOKEN = re.compile(r"[0-9a-f]{32}")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def transition_lock(prefix):
    if (not prefix.is_absolute() or any(p.is_symlink() for p in (prefix,*prefix.parents))
            or not prefix.is_dir() or prefix.stat().st_uid != os.geteuid()
            or prefix.stat().st_mode & 0o022):
        raise PermissionError("unsafe runtime transition root")
    fd = os.open(prefix / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("unsafe runtime transition lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def current_revision(prefix):
    current = prefix / "current"
    if not os.path.lexists(current):
        return None
    if not current.is_symlink():
        raise ValueError("runtime pointer must be a symlink")
    target = os.readlink(current)
    if not re.fullmatch(r"releases/[0-9a-f]{40}", target):
        raise ValueError("invalid runtime pointer")
    return target.split("/")[1]


def verify_release(prefix, revision, *, sync=False):
    if not SHA.fullmatch(revision):
        raise ValueError("invalid runtime revision")
    release = prefix / "releases" / revision
    for folder in (release.parent, release):
        if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o022:
            raise PermissionError("unsafe immutable release root")
    files = {}
    directories = [release]
    for p in release.rglob("*"):
        info = p.lstat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError("unsafe immutable release member")
        if stat.S_ISDIR(info.st_mode):
            directories.append(p)
        elif stat.S_ISREG(info.st_mode):
            files[str(p.relative_to(release))] = p
        else:
            raise PermissionError("unsafe immutable release member")
    manifest = files.pop("manifest.json").read_bytes()
    data = json.loads(manifest)
    if (type(data) is not dict or set(data) != {"revision","sha256"} or data["revision"] != revision
            or type(data["sha256"]) is not dict or set(data["sha256"]) != set(files)):
        raise ValueError("immutable release manifest mismatch")
    for name,p in files.items():
        if hashlib.sha256(p.read_bytes()).hexdigest() != data["sha256"][name]:
            raise ValueError("immutable release digest mismatch")
    if sync:
        for p in [*files.values(), release/"manifest.json"]:
            with p.open("rb") as stream:
                os.fsync(stream.fileno())
        for p in sorted(directories,key=lambda p:len(p.parts),reverse=True):
            sync_directory(p)
        sync_directory(release.parent)
    return hashlib.sha256(manifest).hexdigest()


UNIT_MODULES = {"gway-mcp-gateway.service":"mcp_bearer_gateway",
                "gway-mcp-link.service":"mcp_link_http"}
UNIT_ROOT = Path("/etc/systemd/system")


def unit_bytes(root,name):
    if name not in UNIT_MODULES:
        raise ValueError("unknown runtime unit")
    fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                or stat.S_IMODE(info.st_mode)!=0o644 or info.st_size>32768):
            raise PermissionError("unsafe runtime unit")
        return stream.read()


def snapshot_units(root):
    return {name:base64.b64encode(unit_bytes(root,name)).decode("ascii")
            for name in UNIT_MODULES}


def restore_units(root,units):
    for name,data in units.items():
        raw=base64.b64decode(data,validate=True)
        unit_bytes(root,name)  # reject unsafe replacement paths
        fd,tmp=tempfile.mkstemp(prefix=".runtime-unit-",dir=root)
        path=Path(tmp)
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(raw)
                os.fchmod(stream.fileno(),0o644)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path,root/name)
            sync_directory(root)
        finally:
            path.unlink(missing_ok=True)


def verify_processes(prefix,revision,unit_root,*,physical_slots=False,active_units=None):
    """Evidence for the two long-lived services, not a general code attestation."""
    import pwd
    expected=str(prefix/"current/run.py" if physical_slots else prefix/"releases"/revision/"run.py")
    for name,module in UNIT_MODULES.items():
        if active_units is not None and name not in active_units:
            continue
        user="gway-mcp-gateway" if module=="mcp_bearer_gateway" else "gway-mcp-auth"
        def main_pid():
            result=subprocess.run(["/usr/bin/systemctl","show",name,
                "--property=MainPID","--property=ActiveState","--property=FragmentPath"],
                capture_output=True,text=True,check=True,timeout=5)
            properties=dict(line.split("=",1) for line in result.stdout.splitlines() if "=" in line)
            pid=int(properties.get("MainPID","0"))
            if (pid<=1 or properties.get("ActiveState")!="active"
                    or properties.get("FragmentPath")!=str(unit_root/name)):
                raise RuntimeError("runtime service has no verified active main PID")
            return pid
        pid=main_pid()
        proc=Path("/proc")/str(pid)
        def start():
            return (proc/"stat").read_text().rsplit(")",1)[1].split()[19]
        before=start()
        argv=(proc/"cmdline").read_bytes().split(bytes(1))
        executable=(proc/"exe").stat()
        python=Path("/usr/bin/python3").stat()
        expected_argv=[b"-I",os.fsencode(expected)]
        if physical_slots:
            expected_argv.extend([b"--gway-release",revision.encode()])
        expected_argv.append(module.encode())
        if (proc.stat().st_uid!=pwd.getpwnam(user).pw_uid
                or (executable.st_dev,executable.st_ino)!=(python.st_dev,python.st_ino)
                or argv[1:1+len(expected_argv)]!=expected_argv
                or main_pid()!=pid or start()!=before):
            raise RuntimeError("active process revision not proven: "+name)
        unit_bytes(unit_root,name)


def read_journal(prefix):
    try:
        fd = os.open(prefix / JOURNAL, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 100000:
            raise PermissionError("unsafe runtime transition journal")
        record = json.load(stream)
    if (type(record) is not dict or set(record) != {"token","previous","target","digests","phase","selected","units","auxiliary"}
            or not isinstance(record["token"],str) or not TOKEN.fullmatch(record["token"])
            or not all(isinstance(record[k],str) and SHA.fullmatch(record[k]) for k in ("previous","target"))
            or type(record["digests"]) is not dict
            or set(record["digests"]) != {record["previous"],record["target"]}
            or not all(isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v) for v in record["digests"].values())
            or type(record["auxiliary"]) is not list
            or record["auxiliary"] != sorted(set(record["auxiliary"]))
            or not set(record["auxiliary"]) <= {"coordination","coordination_canary"}
            or type(record["units"]) is not dict
            or set(record["units"]) not in (set(),set(UNIT_MODULES))
            or not all(isinstance(v,str) and len(v)<=44000 for v in record["units"].values())
            or record["phase"] not in ("prepared","frozen","verified")
            or record["selected"] not in (record["previous"],record["target"])):
        raise ValueError("invalid runtime transition journal")
    return record


def write_journal(prefix, record):
    fd,name = tempfile.mkstemp(prefix=".runtime-journal-",dir=prefix)
    path=Path(name)
    try:
        with os.fdopen(fd,"w") as stream:
            json.dump(record,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path,prefix/JOURNAL)
        sync_directory(prefix)
    finally:
        path.unlink(missing_ok=True)


def gate_call(prefix, record, operation):
    helper=prefix/"releases"/record["target"]
    result=subprocess.run(["/usr/bin/sudo","-n","-H","-u","gway-mcp-gateway",
        "/usr/bin/python3","-B","-I","-c",
        "import sys;sys.path.insert(0,sys.argv.pop(1));from gway_remote.watchtower_exec_update_gate import main;main()",
        str(helper),operation,record["token"]],
        cwd="/",capture_output=True,text=True,check=True,timeout=15)
    return json.loads(result.stdout)


def gate_ready(prefix,record):
    report=gate_call(prefix,record,"status")
    return (report.get("legacy_rollback_ready") is True
            and report.get("auxiliary",[])==record["auxiliary"])


def switch_pointer(prefix, revision):
    pending=prefix/".current-new"
    pending.unlink(missing_ok=True)
    pending.symlink_to(Path("releases")/revision)
    pending.replace(prefix/"current")
    sync_directory(prefix)


def transition(prefix, operation, revision, token, *, previous=None, verified=False, unit_root=None):
    prefix=Path(prefix)
    if not SHA.fullmatch(revision) or not TOKEN.fullmatch(token):
        raise ValueError("exact revision and token required")
    with transition_lock(prefix):
        record=read_journal(prefix)
        current=current_revision(prefix)
        if operation=="begin":
            if record is not None:
                raise RuntimeError("pending runtime transition; explicit recovery required")
            if previous is None or current!=previous or not SHA.fullmatch(previous):
                raise RuntimeError("original runtime changed")
            digests={r:verify_release(prefix,r,sync=True) for r in {previous,revision}}
            if not (prefix/"releases"/revision/"gway_remote/watchtower_exec_update_gate.py").is_file():
                raise RuntimeError("candidate gate helper unavailable")
            record={"token":token,"previous":previous,"target":revision,"digests":digests,
                    "phase":"prepared","selected":previous,
                    "units":snapshot_units(unit_root) if unit_root is not None else {}, "auxiliary":[]}
            owner=gate_call(prefix,record,"owner")
            if owner.get("frozen") is not False:
                raise RuntimeError("unowned runtime fence; explicit recovery required")
            record["auxiliary"]=owner.get("auxiliary",[])
            write_journal(prefix,record)
        elif record is None or record["token"]!=token:
            raise RuntimeError("runtime transition ownership mismatch")
        if revision not in (record["previous"],record["target"]) or current not in (record["previous"],record["target"]):
            raise RuntimeError("runtime transition revision mismatch")
        for rev,digest in record["digests"].items():
            if verify_release(prefix,rev)!=digest:
                raise RuntimeError("runtime manifest changed")
        if operation in ("begin","resume"):
            if record["phase"] not in ("prepared","frozen") or revision!=record["target"] or current!=record["previous"]:
                raise RuntimeError("runtime freeze recovery requires original pointer")
            owner=gate_call(prefix,record,"owner")
            if owner.get("auxiliary",[])!=record["auxiliary"]:
                raise RuntimeError("auxiliary ledger membership changed")
            report=gate_call(prefix,record,"freeze")
            if (report.get("legacy_rollback_ready") is not True
                    or report.get("auxiliary",[])!=record["auxiliary"]):
                raise RuntimeError("gateway drain evidence incomplete")
            record["phase"]="frozen"
            write_journal(prefix,record)
        elif operation in ("activate","rollback"):
            expected=record["target"] if operation=="activate" else record["previous"]
            if record["phase"]!="frozen" or revision!=expected:
                raise RuntimeError("runtime transition not frozen or wrong target")
            if not gate_ready(prefix,record):
                raise RuntimeError("gateway drain evidence incomplete")
            if operation=="activate" and current!=revision:
                pending=prefix/".previous-new"
                pending.unlink(missing_ok=True)
                pending.symlink_to(Path("releases")/record["previous"])
                pending.replace(prefix/"previous")
                sync_directory(prefix)
            switch_pointer(prefix,revision)
            if operation=="rollback" and unit_root is not None:
                if set(record["units"])!=set(UNIT_MODULES):
                    raise RuntimeError("missing durable unit snapshot")
                restore_units(unit_root,record["units"])
        elif operation=="finish":
            if not verified or revision!=current:
                raise RuntimeError("explicit verified current revision required")
            if unit_root is not None:
                if set(record["units"])!=set(UNIT_MODULES):
                    raise RuntimeError("missing durable unit snapshot")
                # A rollback must restore the durable unit bytes, not a
                # controller's potentially stale in-memory copy.
                if revision==record["previous"] and revision!=record["target"]:
                    if snapshot_units(unit_root)!=record["units"]:
                        raise RuntimeError("restored units differ from durable snapshot")
                else:
                    expected=prefix/"releases"/revision/"deploy/mcp-bearer"
                    if any(unit_bytes(unit_root,n)!=(expected/n).read_bytes() for n in UNIT_MODULES):
                        raise RuntimeError("installed units differ from selected release")
                verify_processes(prefix,revision,unit_root)
            if record["phase"]=="frozen":
                if not gate_ready(prefix,record):
                    raise RuntimeError("gateway drain evidence incomplete")
                record.update(phase="verified",selected=revision)
                write_journal(prefix,record)
            elif record["phase"]!="verified" or record["selected"]!=revision:
                raise RuntimeError("runtime verification phase mismatch")
            # Crash after thaw but before unlink: do not reacquire the gate
            # or move the pointer; finish only the same verified selection.
            owner=gate_call(prefix,record,"owner")
            if owner.get("auxiliary",[])!=record["auxiliary"]:
                raise RuntimeError("auxiliary ledger membership changed")
            if owner.get("frozen") is True:
                result=gate_call(prefix,record,"thaw")
                if result.get("auxiliary",[])!=record["auxiliary"]:
                    raise RuntimeError("auxiliary ledger membership changed")
            elif owner.get("frozen") is not False:
                raise RuntimeError("invalid gate ownership evidence")
            (prefix/JOURNAL).unlink()
            sync_directory(prefix)
        else:
            raise ValueError("invalid runtime transition operation")
    return record


def build_runtime(archive,candidate,revision,*,physical_slots=False):
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unsafe archive path")
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError("Runtime archive must contain regular files only")
            target = candidate / path
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            for directory in target.parents:
                directory.chmod(0o755)
                if directory == candidate:
                    break
            target.write_bytes(tar.extractfile(member).read())
            target.chmod(0o644)
    (candidate / "run.py").write_text(SLOT_LAUNCHER if physical_slots else LAUNCHER)
    (candidate / "run.py").chmod(0o644)
    manifest = {"revision": revision, "sha256": {
        str(path.relative_to(candidate)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(candidate.rglob("*")) if path.is_file()
    }}
    (candidate / "manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")
    (candidate / "manifest.json").chmod(0o644)
    subprocess.run(["/usr/bin/python3", "-I", str(candidate / "run.py"), "--check"], check=True, capture_output=True, timeout=15)

def stage_slot_candidate(source,revision,prefix):
    """Stage a reviewed runtime in the new physical-slot layout.

    Deliberately not the production activation route yet: a slot swap
    requires service quiescence, not merely a gateway ledger freeze.
    """
    import importlib.util
    spec=importlib.util.spec_from_file_location("release_slots",Path(__file__).with_name("release_slots.py"))
    slots=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(slots)
    if not SHA.fullmatch(revision):
        raise ValueError("exact reviewed commit required")
    actual=subprocess.check_output(["git","-C",str(source),"rev-parse","--verify",revision+"^{commit}"],text=True).strip()
    if actual!=revision:
        raise ValueError("revision is not exact commit")
    archive=subprocess.check_output(["git","-C",str(source),"archive",revision,"gway_remote","deploy/mcp-bearer"])
    prefix=Path(prefix)
    if os.path.lexists(prefix/JOURNAL) or os.path.lexists(prefix/".slot-adoption.json") or (os.path.lexists(prefix/"releases") and not (prefix/"current/.slot-manifest.json").is_file()):
        raise RuntimeError("legacy runtime requires separately authorized migration")
    return slots.Slots(prefix).stage(revision,lambda target:build_runtime(archive,target,revision,physical_slots=True))


def stage(source, revision, prefix, *, stage_only=False):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("An exact 40-character reviewed commit SHA is required")
    actual = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "--verify", revision + "^{commit}"], text=True
    ).strip()
    if actual != revision:
        raise ValueError("Revision is not the exact commit")
    archive = subprocess.check_output(
        ["git", "-C", str(source), "archive", revision, "gway_remote", "deploy/mcp-bearer"]
    )
    prefix = Path(prefix)
    if any(os.path.lexists(prefix/name) for name in (".slot-staging",".slot-build",".slot-transition.json",".slot-transition.lock",".slot-maintenance.json",".slot-adoption.json",".slot-control",".slot-bootstrap.json",".slot-start-blocked",".slot-verify-blocked")) or any(
            os.path.lexists(prefix/name/".slot-manifest.json") for name in ("current","previous")):
        raise RuntimeError("physical slot layout requires slot-aware activation")
    releases = prefix / "releases"
    for directory in (prefix.absolute(), *prefix.absolute().parents, releases):
        if directory.is_symlink():
            raise ValueError("Runtime roots and ancestors must not be symlinks")
    for directory in (prefix, releases):
        if directory.exists() and (not directory.is_dir()
                or directory.stat().st_uid != os.geteuid()
                or directory.stat().st_mode & 0o022):
            raise ValueError("Existing runtime roots must be owned by the installer and not group/world writable")
    releases.mkdir(parents=True, exist_ok=True, mode=0o755)
    prefix.chmod(0o755)
    releases.chmod(0o755)
    release = releases / revision
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=releases) as temp:
        candidate = Path(temp) / "runtime"
        candidate.mkdir(mode=0o755)
        build_runtime(archive, candidate, revision)
        if release.is_symlink():
            raise ValueError("Existing release must not be a symlink")
        if release.exists():
            expected = {str(p.relative_to(candidate)): p.read_bytes()
                        for p in candidate.rglob("*") if p.is_file()}
            observed = {str(p.relative_to(release)): p.read_bytes()
                        for p in release.rglob("*") if p.is_file()}
            paths = [release, *release.rglob("*")]
            unsafe = any(p.is_symlink() or p.stat().st_uid != os.geteuid()
                         or (p.stat().st_mode & 0o777) != (0o755 if p.is_dir() else 0o644)
                         for p in paths)
            if expected != observed or unsafe:
                raise ValueError("Existing immutable release differs; refusing replacement")
        else:
            candidate.rename(release)
    if stage_only:
        print("STAGED MCP revision " + revision + "; pointer unchanged")
        return release
    # The standalone stager may bootstrap an empty prefix or confirm the
    # same release; an existing runtime can switch only via a journal.
    with transition_lock(prefix.absolute()):
        if read_journal(prefix) is not None:
            raise RuntimeError("pending runtime transition; standalone activation refused")
        current=current_revision(prefix)
        if current is not None and current!=revision:
            raise RuntimeError("existing runtime requires guarded transition")
        if current is None:
            if os.path.lexists(prefix/"previous"):
                raise RuntimeError("missing current pointer with retained history; explicit recovery required")
            verify_release(prefix,revision,sync=True)
            switch_pointer(prefix,revision)
    print("STAGED MCP revision " + revision + "; no services started or enabled")
    return release


def main():
    # Explicit maintenance uses the same installer entrypoint but the
    # independent root-owned physical-slot transaction coordinator.
    import sys
    if sys.argv[1:2]==["--slot-maintenance"]:
        script=Path(__file__).with_name("slot-maintenance.py")
        os.execv(sys.executable,[sys.executable,str(script),"--kind","watchtower",*sys.argv[2:]])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--revision", required=True)
    parser.add_argument("--prefix", type=Path, default=Path("/opt/gway-mcp"))
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--stage-two-slots", action="store_true", help="Stage only in a separate physical-slot root")
    parser.add_argument("--operation",choices=("begin","resume","activate","rollback","finish"))
    parser.add_argument("--previous")
    parser.add_argument("--token")
    parser.add_argument("--verified",action="store_true")
    args = parser.parse_args()
    if args.stage_two_slots:
        if args.operation or args.stage_only or args.prefix==Path("/opt/gway-mcp"):
            parser.error("two-slot staging requires an explicit separate root; no activation")
        print(json.dumps(stage_slot_candidate(args.source,args.revision,args.prefix),sort_keys=True))
    elif args.operation:
        if os.geteuid()!=0 or args.stage_only or args.token is None:
            parser.error("root, token and explicit transition operation required")
        transition(args.prefix,args.operation,args.revision,args.token,
                   previous=args.previous,verified=args.verified,unit_root=UNIT_ROOT)
    else:
        # No new commit-named directories for an already installed
        # runtime through the legacy CLI (including stage-only).
        if os.path.lexists(args.prefix/"current") and current_revision(args.prefix)!=args.revision:
            raise RuntimeError("existing runtime upgrade requires physical-slot maintenance")
        stage(args.source, args.revision, args.prefix, stage_only=args.stage_only)


if __name__ == "__main__":
    main()
