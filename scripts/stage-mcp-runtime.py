#!/usr/bin/env python3
"""Stage immutable MCP releases and supervise journal-bound runtime transitions."""
import argparse
import ast
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import pwd
import fcntl
import stat
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

LAUNCHER = '''import importlib
from pathlib import Path
import os
import runpy
import sys
# Pin the actual interpreter argv to the immutable release before importing a service.
if len(sys.argv)>1 and sys.argv[1] in ('mcp_http','mcp_bearer_gateway','mcp_link_http'):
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
elif command == "probe_recovery":
    runpy.run_module("gway_remote.mcp_health_probe_recovery", run_name="__main__")
elif command == "android_provider":
    runpy.run_module("gway_remote.mcp_android", run_name="__main__")
elif command == "bearer":
    sys.argv.insert(1, "bearer")
    runpy.run_module("gway_remote.__main__", run_name="__main__")
else:
    raise SystemExit("Expected --check, bearer, android_provider or an MCP service module")
'''


WATCHTOWER_ROOT = Path("/opt/gway-mcp")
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


HELD_TRANSITION_LOCK = ContextVar("held_transition_lock", default=None)


@contextmanager
def transition_lock(prefix, *, create=True):
    if (not prefix.is_absolute() or any(p.is_symlink() for p in (prefix,*prefix.parents))
            or not prefix.is_dir() or prefix.stat().st_uid != os.geteuid()
            or prefix.stat().st_mode & 0o022):
        raise PermissionError("unsafe runtime transition root")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(prefix / LOCK, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("unsafe runtime transition lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held = HELD_TRANSITION_LOCK.set((prefix, fd))
        try:
            yield
        finally:
            HELD_TRANSITION_LOCK.reset(held)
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
    return _verify_release(prefix, revision, os.geteuid(), sync=sync)


WATCHTOWER_RELEASE_UID = 0


def watchtower_release_digest(prefix, revision):
    """Read-only root-owned runtime check under the ordinary operator lock."""
    def require_selection():
        info = prefix.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != WATCHTOWER_RELEASE_UID or info.st_mode & 0o022:
            raise PermissionError("unsafe Watchtower runtime root")
        try:
            (prefix / JOURNAL).lstat()
        except FileNotFoundError:
            pass
        else:
            raise RuntimeError("pending Watchtower transition")
        if current_revision(prefix) != revision:
            raise RuntimeError("Watchtower selection changed")

    require_selection()
    digest = _verify_release(prefix, revision, WATCHTOWER_RELEASE_UID)
    require_selection()
    return digest


def _manifest_object(pairs):
    """Require unique keys in both the envelope and the file digest map."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate manifest key")
    return obj


def _verify_release(prefix, revision, owner, *, sync=False):
    if not SHA.fullmatch(revision):
        raise ValueError("invalid runtime revision")
    release = prefix / "releases" / revision
    for folder in (release.parent, release):
        if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != owner or folder.stat().st_mode & 0o022:
            raise PermissionError("unsafe immutable release root")
    files = {}
    directories = [release]
    # Explicit traversal propagates unreadable directory errors to the operator.
    pending = list(release.iterdir())
    while pending:
        p = pending.pop()
        info = p.lstat()
        if info.st_uid != owner or info.st_mode & 0o022:
            raise PermissionError("unsafe immutable release member")
        if stat.S_ISDIR(info.st_mode):
            directories.append(p)
            pending.extend(p.iterdir())
        elif stat.S_ISREG(info.st_mode):
            files[str(p.relative_to(release))] = p
        else:
            raise PermissionError("unsafe immutable release member")
    try:
        manifest = files.pop("manifest.json").read_bytes()
    except (KeyError, FileNotFoundError):
        raise ValueError("immutable release manifest missing") from None
    try:
        data = json.loads(manifest, object_pairs_hook=_manifest_object)
    except (ValueError, RecursionError):
        raise ValueError("immutable release manifest invalid") from None
    if (type(data) is not dict or set(data) != {"revision","sha256"} or data["revision"] != revision
            or type(data["sha256"]) is not dict):
        raise ValueError("immutable release manifest mismatch")
    extra = files.keys() - data["sha256"].keys()
    missing = data["sha256"].keys() - files.keys()
    if extra or missing:
        bytecode = sum(name.endswith(".pyc") for name in extra)
        raise ValueError(f"immutable release manifest mismatch extra={len(extra)} "
                         f"missing={len(missing)} bytecode={bytecode}")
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


def verify_processes(prefix,revision,unit_root):
    """Evidence for the two long-lived services, not a general code attestation."""
    import pwd
    expected=str(prefix/"releases"/revision/"run.py")
    for name,module in UNIT_MODULES.items():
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
        if (proc.stat().st_uid!=pwd.getpwnam(user).pw_uid
                or (executable.st_dev,executable.st_ino)!=(python.st_dev,python.st_ino)
                or len(argv)<5 or argv[1:4]!=[b"-I",os.fsencode(expected),module.encode()]
                or main_pid()!=pid or start()!=before):
            raise RuntimeError("active process revision not proven: "+name)
        unit_bytes(unit_root,name)


def read_journal(prefix, *, local=False):
    try:
        fd = os.open(prefix / JOURNAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 100000:
            raise PermissionError("unsafe runtime transition journal")
        record = json.load(stream, object_pairs_hook=_manifest_object)
    if (type(record) is not dict or ("supervised" in record and record["supervised"] is not True)
            or set(record) - {"supervised"} != {"token","previous","target","digests","phase","selected","units","auxiliary"}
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
            or (record["phase"] not in ("prepared","frozen","verified","compatible")
                and not (local and record["phase"] == "local_rollback"
                         and not record["units"] and not record["auxiliary"]
                         and record["previous"] != record["target"]))
            or record["selected"] not in (record["previous"],record["target"])
            or (record["phase"] != "verified" and record["selected"] != record["previous"])
            or ("supervised" in record and not record["units"])):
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


GATE_FAILURE_CODES = frozenset({
    "helper_error", "owner_mismatch", "auxiliary_freeze_failed",
    "permission_denied", "ledger_busy", "ledger_error",
})
GATE_COUNTERS = ("dispatching", "profile_bindings", "periodic_inflight")


def gate_failure_detail(stdout):
    # A subprocess failure is never success. Render only our fixed vocabulary
    # and validated counters, never child stderr, argv, or unknown JSON fields.
    if len(stdout) > 512:
        return "invalid_failure_report"
    try:
        report = json.loads(stdout)
    except (ValueError, RecursionError):
        return "invalid_failure_report"
    if not isinstance(report, dict) or report.get("schema") != "watchtower-gate-failure/v1":
        return "invalid_failure_report"
    reason = report.get("reason")
    if isinstance(reason, str) and reason in GATE_FAILURE_CODES:
        if set(report) == {"schema", "reason"}:
            return reason
    elif reason == "drain_blocked":
        if (set(report) == {"schema", "reason", *GATE_COUNTERS}
                and all(type(report[key]) is int and 0 <= report[key] <= 999999999
                        for key in GATE_COUNTERS)
                and any(report[key] for key in GATE_COUNTERS)):
            return reason + " " + " ".join(f"{key}={report[key]}" for key in GATE_COUNTERS)
    return "invalid_failure_report"


class GateCallError(RuntimeError):
    pass


def live_package_epoch(release):
    """Only an explicit matching immutable ledger contract permits live replacement."""
    marker = release / "gway_remote/__init__.py"
    if not marker.is_file() or marker.is_symlink():
        return None
    values = [ast.literal_eval(node.value) for node in ast.parse(marker.read_text()).body
              if isinstance(node, ast.Assign) and any(
                  isinstance(t, ast.Name) and t.id == "LIVE_PACKAGE_COMPATIBILITY"
                  for t in node.targets)]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not int or values[0] < 1:
        raise ValueError("invalid live package compatibility epoch")
    return values[0]


def compatible_transition(prefix, record):
    old = live_package_epoch(prefix / "releases" / record["previous"])
    return old is not None and old == live_package_epoch(
        prefix / "releases" / record["target"])


def profile_ledger_version(release):
    """Verified immutable source declaration; bridge the exact reviewed v2 implementation."""
    pkg = release / "gway_remote"
    contract = pkg / "node_exec_contract.py"
    transport = pkg / "watchtower_exec_transport.py"
    auth = pkg / "watchtower_exec_auth.py"

    def literal(path, name):
        if not path.is_file():
            return None
        values = [ast.literal_eval(n.value) for n in ast.parse(path.read_text()).body
                  if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name)
                    and t.id == name for t in n.targets)]
        return values[0] if len(values) == 1 else None

    if literal(contract, "PROFILE_PROTOCOL_VERSION") != 2:
        return None
    version = literal(transport, "WATCHTOWER_PROFILE_LEDGER_VERSION")
    if type(version) is int and version in (2, 3):
        return version
    # Exact pre-declaration profile-aware implementation, introduced by #981.
    # Both the dispatch and ledger implementation must match, not just the
    # protocol constant shared by other components.
    if (transport.is_file() and auth.is_file()
            and hashlib.sha256(transport.read_bytes()).hexdigest() ==
                "142027db8eba1e46fd23dc7888baecf1649317cc708625e206070f863ef1cf62"
            and hashlib.sha256(auth.read_bytes()).hexdigest() ==
                "9a5a458ea1f49619664270b8aa1c2e8a9b940d7793b0febaff2225390f645823"):
        return 2
    return None


def profile_transition(prefix, record):
    # Callers have verified the journal's immutable manifest digests.
    if "previous" not in record:
        return False
    old, new = (profile_ledger_version(prefix / "releases" / record[k])
                for k in ("previous", "target"))
    return old in (2, 3) and new in (2, 3) and new >= old


def memory_admission_transition(prefix, record):
    """Only the reviewed forward memory-policy adoption; not live-compatible."""
    if "previous" not in record:
        return False
    old, new = (prefix / "releases" / record[k] for k in ("previous", "target"))
    return (live_package_epoch(old) == 1 and live_package_epoch(new) == 2
            and profile_ledger_version(old) == 2 and profile_ledger_version(new) == 3)


def transition_ready(prefix, record, report):
    if memory_admission_transition(prefix, record) and not record.get("auxiliary"):
        return report.get("memory_forward_ready") is True
    key = "profile_rollback_ready" if profile_transition(prefix, record) else "legacy_rollback_ready"
    return report.get(key) is True


def run_gate_helper(prefix, record, revision, operation, extra=(), *, timeout=15):
    guarded = record.get("supervised") is True
    bootstrap = "import sys;sys.path.insert(0,sys.argv.pop(1));"
    if guarded:
        bootstrap += "sys.argv.insert(2,sys.stdin.read());"
    bootstrap += "from gway_remote.watchtower_exec_update_gate import main;main()"
    argv = ["/usr/bin/python3", "-B", "-I", "-c", bootstrap,
            str(prefix / "releases" / revision), operation]
    if not guarded:
        argv.append(record["token"])
    argv.extend(extra)
    if guarded:
        held = HELD_TRANSITION_LOCK.get()
        if held is None or held[0] != prefix:
            raise RuntimeError("gate helper requires the held transition lock")
        # The same open-file description survives a killed stager until the
        # helper exits. The inherited descriptor is read-only.
        account = pwd.getpwnam("gway-mcp-gateway")
        if account.pw_uid == 0 or account.pw_gid == 0:
            raise PermissionError("unsafe gateway service identity")
        identity = ["/usr/bin/setpriv", f"--reuid={account.pw_uid}",
                    f"--regid={account.pw_gid}", "--init-groups", "--reset-env"]
        pass_fds = (held[1],)
    else:
        identity = ["/usr/bin/sudo", "-n", "-H", "-u", "gway-mcp-gateway"]
        pass_fds = ()
    return subprocess.run([*identity, *argv], cwd="/", capture_output=True,
                          text=True, check=False, timeout=timeout, pass_fds=pass_fds,
                          input=record["token"] if guarded else None)


def gate_call(prefix, record, operation):
    try:
        extra = (["--profile-aware"] if operation in ("freeze", "status", "thaw")
                 and profile_transition(prefix, record) else [])
        if memory_admission_transition(prefix, record) and not record.get("auxiliary"):
            if operation in ("freeze", "status", "thaw"):
                extra.append("--memory-forward")
            extra.append("--primary-only")
        elif operation == "owner" and (record.get("phase") == "compatible" or
                (record.get("supervised") and record.get("phase") == "verified"
                 and compatible_transition(prefix, record))):
            extra.append("--primary-only")
        result = run_gate_helper(prefix, record, record["target"], operation, extra)
    except subprocess.TimeoutExpired:
        raise GateCallError(f"watchtower_gate {operation} helper_timeout") from None
    except OSError:
        raise GateCallError(f"watchtower_gate {operation} helper_launch_failed") from None
    except UnicodeError:
        raise GateCallError(f"watchtower_gate {operation} invalid_helper_output") from None
    if result.returncode:
        detail = (gate_failure_detail(result.stdout) if result.returncode == 78
                  else "helper_exit_failed")
        raise GateCallError(f"watchtower_gate {operation} {detail}")
    try:
        report = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise GateCallError(f"watchtower_gate {operation} invalid_helper_output") from None
    if not isinstance(report, dict) or report.get("schema") == "watchtower-gate-failure/v1":
        raise GateCallError(f"watchtower_gate {operation} invalid_helper_output")
    return report


def validate_runtime_manifests(prefix, record):
    for rev, digest in record["digests"].items():
        if verify_release(prefix, rev) != digest:
            raise RuntimeError("runtime manifest changed")


def validate_prepared_original(prefix, record, unit_root):
    if (record is None or record["phase"] != "prepared"
            or current_revision(prefix) != record["previous"]
            or record["selected"] != record["previous"]):
        raise RuntimeError("not an untouched owned preparation")
    validate_runtime_manifests(prefix, record)
    if snapshot_units(unit_root) != record["units"]:
        raise RuntimeError("original unit snapshot changed")


def prepared_owner(prefix, record):
    owner = gate_call(prefix, record, "owner")
    if (type(owner.get("frozen")) is not bool
            or owner.get("auxiliary") != record["auxiliary"]):
        raise RuntimeError("prepared transition ownership or membership changed")
    return owner


def validate_untouched_preparation(prefix, record, unit_root):
    validate_prepared_original(prefix, record, unit_root)
    if prepared_owner(prefix, record)["frozen"]:
        raise RuntimeError("prepared transition has acquired or changed fences")


def abort_prepared(prefix, revision, token, unit_root):
    """Abort only an untouched preparation with no acquired fence."""
    with transition_lock(prefix):
        record = read_journal(prefix)
        if record is None or record["token"] != token or record["target"] != revision:
            raise RuntimeError("not an untouched owned preparation")
        validate_untouched_preparation(prefix, record, unit_root)
        (prefix / JOURNAL).unlink()
        sync_directory(prefix)


def retain_journal(prefix, directory):
    """Durably retain the exact journal inode under its content digest."""
    history = prefix / directory
    history.mkdir(mode=0o700, exist_ok=True)
    info = history.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PermissionError("unsafe preparation receipt directory")
    journal = prefix / JOURNAL
    archived = history / (hashlib.sha256(journal.read_bytes()).hexdigest() + ".json")
    try:
        os.link(journal, archived, follow_symlinks=False)
    except FileExistsError:
        if not os.path.samestat(archived.lstat(), journal.lstat()):
            raise RuntimeError("preparation receipt identity mismatch")
    sync_directory(history)
    sync_directory(prefix)


def archive_preparation(prefix, *, completed=False):
    """Retain the journal before clearing the verified transition."""
    retain_journal(prefix, ".runtime-transition-receipts" if completed
                   else ".runtime-preparation-receipts")
    (prefix / JOURNAL).unlink()
    sync_directory(prefix)


def recover_prepared_locked(prefix, record, unit_root):
    """Compensate a failed acquisition, never an activation or uncertain switch."""
    validate_prepared_original(prefix, record, unit_root)
    if record.get("supervised") and compatible_transition(prefix, record):
        raise RuntimeError("unexpected preparation on compatible transition")
    verify_processes(prefix, record["previous"], unit_root)
    if record.get("supervised"):
        verify_watchtower_http()
        # Do not invoke the release helper or thaw on stale pre-probe evidence.
        validate_prepared_original(prefix, record, unit_root)
    if prepared_owner(prefix, record)["frozen"]:
        result = gate_call(prefix, record, "thaw")
        if result.get("thawed") is not True or result.get("auxiliary") != record["auxiliary"]:
            raise RuntimeError("incomplete prepared thaw evidence")
    # The helper validates exact ownership and readiness in its transactions.
    # Do not archive if any fence remains or original runtime evidence changed.
    validate_untouched_preparation(prefix, record, unit_root)
    verify_processes(prefix, record["previous"], unit_root)
    archive_preparation(prefix)


def recover_prepared(prefix, revision, token, unit_root):
    """Explicit recovery by the independent deployment operator; no new token."""
    with transition_lock(prefix):
        record = read_journal(prefix)
        if record is None or record["token"] != token or record["target"] != revision:
            raise RuntimeError("not an untouched owned preparation")
        recover_prepared_locked(prefix, record, unit_root)


@contextmanager
def existing_deployment_lock(path, owner_uid):
    """Acquire the existing operator lock without creating a second authority."""
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise PermissionError("unsafe deployment lock path")
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise PermissionError("unsafe deployment lock identity")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(info, path.lstat()):
            raise PermissionError("deployment lock replaced")
        yield fd
    finally:
        os.close(fd)


def configured_deployment_lock(config):
    """Resolve the existing operator lock from a root-owned policy."""
    import pwd
    if not config.is_absolute() or any(p.is_symlink() for p in (config, *config.parents)):
        raise PermissionError("unsafe recovery policy path")
    for parent in config.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe recovery policy directory")
    fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > 1024):
            raise PermissionError("unsafe recovery policy")
        policy = json.load(stream)
    if (type(policy) is not dict or set(policy) != {"deployment_user"}
            or type(policy["deployment_user"]) is not str):
        raise ValueError("invalid recovery policy")
    account = pwd.getpwnam(policy["deployment_user"])
    home = Path(account.pw_dir)
    if account.pw_uid == 0 or not home.is_absolute():
        raise ValueError("invalid deployment home")
    return home / ".local/state/gway-remote/deploy.lock", account.pw_uid


def reconcile_with_deployment_lock(prefix, unit_root, lock_path, owner_uid):
    """Preserve deployment-before-transition lock ordering."""
    with existing_deployment_lock(lock_path, owner_uid):
        return reconcile_abandoned_preparation(prefix, unit_root)


def verify_watchtower_http():
    """Independent loopback verification; never use an inherited proxy."""
    import time
    import urllib.request
    import urllib.error
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for attempt in range(5):
        try:
            try:
                with opener.open("http://127.0.0.1:19010/mcp", timeout=3):
                    raise RuntimeError("unexpected gateway response")
            except urllib.error.HTTPError as exc:
                if exc.code != 405:
                    raise
            with opener.open("http://127.0.0.1:19012/.well-known/oauth-authorization-server", timeout=3) as response:
                if response.status != 200:
                    raise RuntimeError("unexpected OAuth response")
                metadata = json.loads(response.read(65536))
            if (not isinstance(metadata, dict) or metadata.get("issuer") != "https://remote.arthexis.com"
                    or metadata.get("authorization_response_iss_parameter_supported") is not True
                    or not isinstance(metadata.get("code_challenge_methods_supported"), list)
                    or "S256" not in metadata["code_challenge_methods_supported"]):
                raise RuntimeError("unexpected OAuth metadata")
            return
        except (OSError, ValueError, RuntimeError):
            if attempt == 4:
                raise RuntimeError("Watchtower loopback health not verified") from None
            time.sleep(1)


RECOVERY_UNIT = "gway-mcp-boot-reconciliation.service"


def recovery_invocation():
    """Read and project fixed systemd fields and allowlisted journal evidence."""
    def query(argv):
        return subprocess.run(argv, capture_output=True, text=True, check=True,
                              timeout=10).stdout

    fields = dict(line.split("=", 1) for line in query([
        "/usr/bin/systemctl", "show", RECOVERY_UNIT, "--property=InvocationID",
        "--property=Result", "--property=ExecMainStatus",
    ]).splitlines() if "=" in line)
    invocation = fields.get("InvocationID", "")
    result = fields.get("Result", "")
    status = fields.get("ExecMainStatus", "")
    report = {
        "result": result if result in ("success", "exit-code", "signal", "timeout",
                                       "resources", "start-limit-hit") else "unavailable",
        "exit_status": int(status) if re.fullmatch(r"[0-9]{1,3}", status) else None,
        "phase": None,
        "failure": "unavailable",
    }
    if not TOKEN.fullmatch(invocation) or invocation == "0" * 32:
        # A failed oneshot may already have lost its in-memory invocation ID.
        rows = query(["/usr/bin/journalctl", "--no-pager", "--output=json",
                      "--output-fields=_SYSTEMD_INVOCATION_ID", "-n", "1",
                      "_SYSTEMD_UNIT=" + RECOVERY_UNIT]).splitlines()
        invocation = json.loads(rows[0]).get("_SYSTEMD_INVOCATION_ID", "") if rows else ""
        if not isinstance(invocation, str) or not TOKEN.fullmatch(invocation):
            return report
    report["invocation"] = invocation
    lines = query(["/usr/bin/journalctl", "--no-pager", "--output=cat", "-n", "50",
                   "-u", RECOVERY_UNIT, "_SYSTEMD_INVOCATION_ID=" + invocation]).splitlines()
    errors = {
        "unsafe runtime transition journal": "unsafe_journal",
        "invalid runtime transition journal": "invalid_journal",
        "runtime manifest changed": "manifest_mismatch",
        "verified selection changed": "selection_mismatch",
        "unsafe recovery policy directory": "unsafe_recovery_policy",
        "unsafe deployment lock identity": "unsafe_deployment_lock",
        "unsafe runtime transition lock": "unsafe_transition_lock",
        "unsafe runtime transition root": "unsafe_runtime_root",
        "Watchtower loopback health not verified": "health_failed",
        "gateway drain evidence incomplete": "drain_unverified",
        "unsupervised transition requires operator review": "unsupervised_journal",
        "unrecognized service unit during rollback": "unexpected_unit",
    }
    for line in lines:
        phase = re.fullmatch(r"watchtower_recovery_phase (prepared|compatible|frozen|verified)", line)
        if phase:
            report["phase"] = phase[1]
        error = re.fullmatch(r"(?:RuntimeError|PermissionError|ValueError): (.*)", line)
        if error and error[1] in errors:
            report["failure"] = errors[error[1]]
        elif re.fullmatch(r"BlockingIOError: \[Errno (11|35)\] .*", line):
            report["failure"] = "lock_busy"
        elif line.startswith("FileNotFoundError: "):
            report["failure"] = "required_file_missing"
    return report


SUPERVISOR_UNIT = "gway-mcp-transaction.service"
SUPERVISOR_MARKER = r"gway_mcp_transaction ([0-9a-f]{32}) (configuration|admission|checkout|ansible|cleanup|postcheck|complete)"


SUPERVISOR_PHASE = ContextVar("supervisor_phase", default="configuration")
FAILURE_RECEIPT = (
    r"gway_mcp_failure_v1 ([0-9a-f]{32}) ([0-9a-f]{40}) "
    r"(configuration|admission|checkout|publication|ansible|cleanup|postcheck|complete) "
    r"(permission|missing|os_error|runtime|invalid|other|exit_-?[0-9]{1,3})"
)


TASK_EVENT = (
    r"gway_mcp_task_v1 ([0-9a-f]{32}) "
    r"(task_failed|unreachable|gate_(?:owner|freeze)_(?:owner_mismatch|permission_denied|ledger_busy|"
    r"ledger_error|helper_timeout|helper_exit_failed|drain_blocked)) ([A-Za-z0-9][A-Za-z0-9 /_-]{0,127})"
)
DEPLOY_POLICY = Path("/etc/systemd/journald@gway-mcp-deploy.conf.d/60-retention.conf")
DEPLOY_SOCKET = "/run/systemd/journal.gway-mcp-deploy/socket"


def send_event(path, message, priority):
    import socket
    packet = f"PRIORITY={priority}\nSYSLOG_IDENTIFIER=gway-mcp-deploy\nMESSAGE={message}\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.setblocking(False)
        client.sendto(packet.encode("ascii"), path)


def deployment_event(message, priority=6):
    """False means the selected transport failed, even when fallback worked."""
    if os.environ.get("GWAY_MCP_DEPLOY_EVENTS") != "1":
        return True
    attempt = os.environ.get("GWAY_MCP_TRANSACTION_ATTEMPT", "")
    if not TOKEN.fullmatch(attempt) or len(message) > 256:
        return False
    if (failure := re.fullmatch(FAILURE_RECEIPT, message)) and failure[1] == attempt:
        fallback = message.replace("gway_mcp_failure_v1", "gway_mcp_fallback_v1", 1)
    elif (marker := re.fullmatch(SUPERVISOR_MARKER, message)) and marker[1] == attempt:
        fallback = f"gway_mcp_transport_v1 {attempt} {marker[2]}"
    elif (task := re.fullmatch(TASK_EVENT, message)) and task[1] == attempt:
        fallback = f"gway_mcp_transport_v1 {attempt} task"
    elif re.fullmatch(r'    "msg": "gway_mcp_compatible ' + attempt + r' [0-9a-f]{40}"', message):
        fallback = f"gway_mcp_transport_v1 {attempt} witness"
    else:
        return False
    try:
        send_event(DEPLOY_SOCKET, message, priority)
        return True
    except OSError:
        try:
            send_event("/run/systemd/journal/socket", fallback, 3)
        except OSError:
            pass  # Preserve the original error even when both sockets fail.
        return False


def supervisor_failure(revision, error):
    """One bounded error line. Never serialize exception text, argv or child output."""
    attempt = os.environ.get("GWAY_MCP_TRANSACTION_ATTEMPT", "")
    code = "other"
    if isinstance(error, subprocess.CalledProcessError):
        code = f"exit_{error.returncode}"
    else:
        for kind, label in ((PermissionError, "permission"), (FileNotFoundError, "missing"),
                            (OSError, "os_error"), (ValueError, "invalid"), (RuntimeError, "runtime")):
            if isinstance(error, kind):
                code = label
                break
    line = f"gway_mcp_failure_v1 {attempt} {revision} {SUPERVISOR_PHASE.get()} {code}"
    if re.fullmatch(FAILURE_RECEIPT, line):
        deployment_event(line, 3)


def reviewed_watchtower_task_names():
    """Only static task labels from the protected checkout can be published."""
    root = Path(__file__).resolve().parent.parent / "ansible"
    paths = [root / "playbooks/watchtower-mcp.yml",
             *sorted((root / "playbooks/tasks/watchtower").glob("mcp-*.yml")),
             *sorted((root / "roles/gway_remote/tasks").glob("watchtower-mcp-*.yml"))]
    return {match[1] for path in paths for line in path.read_text().splitlines()
            if (match := re.fullmatch(r" *- name: ([A-Za-z0-9][A-Za-z0-9 /_-]{0,127})", line))}


def supervisor_evidence(lines, attempt, task_names):
    failures = []
    task = None
    phase = None
    codes = {
        "Watchtower admission failed without a validated diagnostic": "admission_unclassified",
        "runtime manifest changed": "manifest_mismatch",
        "watchtower compatible runtime changed": "compatibility_changed",
    }
    for line in lines:
        marker = re.fullmatch(SUPERVISOR_MARKER, line)
        if marker:
            if marker[1] != attempt:
                raise ValueError("mixed Watchtower supervisor transcript")
            phase = marker[2]
            task = None
        elif (failure := re.fullmatch(FAILURE_RECEIPT, line)):
            if failure[1] != attempt:
                raise ValueError("mixed Watchtower failure receipt")
            failures.append({"revision": failure[2], "phase": failure[3], "code": failure[4]})
        elif phase == "ansible" and (event := re.fullmatch(TASK_EVENT, line)):
            if event[1] != attempt:
                raise ValueError("mixed Watchtower task receipt")
            failures.append({"task": event[3] if event[3] in task_names else None, "code": event[2]})
        elif phase == "ansible":
            heading = re.fullmatch(r"TASK \[(.*)\] +\*+", line)
            if heading:
                label = heading[1].rsplit(" : ", 1)[-1]
                task = label if label in task_names else None
                continue
            if line.startswith(("fatal: [localhost]: FAILED!", "fatal: [localhost]: UNREACHABLE!")):
                code = "unreachable" if ": UNREACHABLE!" in line else "task_failed"
                message = line.partition(" => ")[2]
                if message.startswith("{"):
                    try:
                        payload = json.loads(message)
                        if isinstance(payload, dict) and isinstance(payload.get("msg"), str):
                            code = codes.get(payload["msg"], code)
                            gate = re.fullmatch(r"watchtower_gate (owner|freeze) (owner_mismatch|permission_denied|ledger_busy|ledger_error|helper_timeout|helper_exit_failed)", payload["msg"])
                            if gate:
                                code = "gate_" + gate[1] + "_" + gate[2]
                    except ValueError:
                        pass
                failures.append({"task": task, "code": code})
    return {"attempt": attempt, "phase": phase, "failures": failures[-8:]}


def selected_supervisor(rows):
    """Project one bounded attempt without relying on journalctl -n 1 --grep."""
    lines = []
    invocations = set()
    attempt = None
    for raw in rows:
        row = json.loads(raw)
        message = row.get("MESSAGE") if isinstance(row, dict) else None
        if not isinstance(message, str) or len(message) > 256:
            continue
        marker = re.fullmatch(SUPERVISOR_MARKER, message)
        event = marker or re.fullmatch(TASK_EVENT, message) or re.fullmatch(FAILURE_RECEIPT, message)
        if not event:
            continue
        if marker and marker[2] == "configuration":
            lines.clear()
            invocations.clear()
            attempt = marker[1]
        if attempt is None:
            continue  # The bounded window may start halfway through an older run.
        if attempt != event[1]:
            return {"status": "mixed_or_truncated"}
        if row.get("_SYSTEMD_INVOCATION_ID"):
            invocations.add(row["_SYSTEMD_INVOCATION_ID"])
        lines.append(message)
    if not lines or len(invocations) > 1:
        return {"status": "marker_unavailable"}
    return supervisor_evidence(lines, attempt, reviewed_watchtower_task_names())


def inspect_supervisor():
    """Read only the last transaction invocation, without copying its log."""
    def query(argv):
        return subprocess.run(argv, capture_output=True, text=True, check=True,
                              timeout=10).stdout

    journal = ["/usr/bin/journalctl", "--no-pager", "--unit=" + SUPERVISOR_UNIT]
    if DEPLOY_POLICY.is_file():
        rows = query([*journal, "--namespace=gway-mcp-deploy", "--output=json",
                      "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID", "-n", "250",
                      "SYSLOG_IDENTIFIER=gway-mcp-deploy"])
        return selected_supervisor(rows.splitlines())
    found = query([*journal, "--output=json", "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID",
                   "-n", "1", "--grep=^" + SUPERVISOR_MARKER + "$"])
    if not found:
        return {"status": "marker_unavailable"}
    row = json.loads(found)
    message = row.get("MESSAGE")
    marker = re.fullmatch(SUPERVISOR_MARKER, message) if isinstance(message, str) else None
    if marker is None:
        return {"status": "invalid_marker"}
    invocation = row.get("_SYSTEMD_INVOCATION_ID")
    filters = ["--output=cat", "-n", "250",
               r"--grep=^(gway_mcp_transaction |gway_mcp_failure_v1 |gway_mcp_task_v1 |TASK \[|fatal: \[)"]
    if isinstance(invocation, str) and TOKEN.fullmatch(invocation):
        try:
            lines = query([*journal, "_SYSTEMD_INVOCATION_ID=" + invocation, *filters]).splitlines()
        except subprocess.SubprocessError:
            lines = []
    else:
        lines = []

    origin = f"gway_mcp_transaction {marker[1]} configuration"
    if origin not in lines:
        # Some journal records are indexed by the systemd unit but have no
        # invocation field. Accept only a complete, bounded attempt segment.
        lines = query([*journal, *filters]).splitlines()
    if origin not in lines:
        return {"status": "attempt_start_unavailable", "attempt": marker[1], "phase": marker[2]}
    report = supervisor_evidence(lines[lines.index(origin):], marker[1], reviewed_watchtower_task_names())
    if report["phase"] != marker[2]:
        return {"status": "attempt_changed", "attempt": marker[1]}
    return report


def inspect_fence(path, table, token, uid):
    """Read committed SQLite state without schema creation or fence operations."""
    import sqlite3
    parent = path.parent.lstat()
    info = path.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077
            or not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077):
        return "unsafe_ledger"
    # Do not create SQLite WAL/SHM files from diagnostics.
    with path.open("rb") as handle:
        header = handle.read(20)
    if len(header) != 20 or header[:16] != b"SQLite format 3\x00":
        return "invalid_ledger"
    if header[18:20] == b"\x02\x02":
        for suffix in ("-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix).lstat()
            if not stat.S_ISREG(sidecar.st_mode) or sidecar.st_uid != uid or sidecar.st_mode & 0o077:
                return "unsafe_ledger_sidecar"
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
            return "gate_table_absent"
        queries = {
            "request_admission_gate": "SELECT token FROM request_admission_gate LIMIT 2",
            "coordination_transition_gate": "SELECT token FROM coordination_transition_gate LIMIT 2",
        }
        rows = db.execute(queries[table]).fetchall()
        if not rows:
            return "clear"
        if len(rows) != 1 or type(rows[0][0]) is not str or not TOKEN.fullmatch(rows[0][0]):
            return "invalid_fence"
        return "owned" if rows[0][0] == token else "foreign"
    finally:
        db.close()


def inspect_watchtower(prefix, unit_root, config):
    """Project evidence only. Never reopen admission, stage or run recovery."""
    import sqlite3

    report = {"schema": "watchtower-recovery-inspection/v1"}
    try:
        report["last_invocation"] = recovery_invocation()
    except (OSError, ValueError, subprocess.SubprocessError):
        report["last_invocation"] = {"result": "unavailable"}

    try:
        report["last_supervisor"] = inspect_supervisor()
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        report["last_supervisor"] = {"status": "unavailable"}

    stage = "deployment_lock"
    try:
        lock, uid = configured_deployment_lock(config)
        with existing_deployment_lock(lock, uid):
            stage = "transition_lock"
            with transition_lock(prefix, create=False):
                stage = "journal"
                record = read_journal(prefix)
                if record is None:
                    report["journal"] = "absent"
                    stage = "active_runtime"
                    revision = current_revision(prefix)
                    report["pointer"] = revision
                    if revision is None:
                        report["active_runtime"] = "unavailable"
                        return report
                    first = watchtower_release_digest(prefix, revision)
                    verify_processes(prefix, revision, unit_root)
                    verify_watchtower_http()
                    verify_processes(prefix, revision, unit_root)
                    if watchtower_release_digest(prefix, revision) != first:
                        raise RuntimeError("runtime drift during inspection")
                    report["active_runtime"] = "verified"
                    return report
                report["journal"] = "present"
                report["correlation_sha256"] = hashlib.sha256(record["token"].encode()).hexdigest()
                report.update({key: record[key] for key in ("phase", "previous", "selected", "target")})
                report["supervised"] = record.get("supervised") is True
                def selected_units():
                    revision = record["selected"]
                    if revision == record["previous"] and revision != record["target"]:
                        if snapshot_units(unit_root) != record["units"]:
                            raise RuntimeError("snapshot mismatch")
                    else:
                        selected = prefix / "releases" / revision / "deploy/mcp-bearer"
                        if any(unit_bytes(unit_root, name) != (selected / name).read_bytes()
                               for name in UNIT_MODULES):
                            raise RuntimeError("selected unit mismatch")

                for key, check in (
                    ("manifests", lambda: validate_runtime_manifests(prefix, record)),
                    ("pointer", lambda: current_revision(prefix)),
                    ("units", selected_units),
                    ("processes", lambda: verify_processes(prefix, record["selected"], unit_root)),
                    ("loopback_health", verify_watchtower_http),
                ):
                    if key in ("units", "processes") and report["manifests"] != "verified":
                        report[key] = "not_checked"
                        continue
                    try:
                        value = check()
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        report[key] = "failed"
                    else:
                        report[key] = (value or "absent") if key == "pointer" else "verified"
                names = {"primary": ("requests.sqlite3", "request_admission_gate")}
                for name, db in (("coordination", "agentops-coordination.sqlite3"),
                                 ("coordination_canary", "agentops-coordination-canary.sqlite3")):
                    if name in record["auxiliary"]:
                        names[name] = (db, "coordination_transition_gate")
                fences = {}
                report["fences"] = fences
                stage = "fence_identity"
                gateway_uid = pwd.getpwnam("gway-mcp-gateway").pw_uid
                if gateway_uid == 0:
                    raise PermissionError("unsafe gateway identity")
                for name, (filename, table) in names.items():
                    try:
                        fences[name] = inspect_fence(Path("/var/lib/gway-mcp-exec") / filename,
                                                    table, record["token"], gateway_uid)
                    except (OSError, ValueError, sqlite3.Error):
                        fences[name] = "unavailable"
    except BlockingIOError:
        report["blocked"] = stage + "_busy"
    except FileNotFoundError:
        report["blocked"] = stage + "_missing"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        report["blocked"] = stage + "_unverified"
    return report


def reconcile_watchtower(prefix, unit_root, *, original_correlation=None):
    """Caller holds deploy.lock. Keep the runtime lock through verification."""
    with transition_lock(prefix):
        record = read_journal(prefix)
        if record is None:
            return False
        if not record.get("supervised") or set(record["units"]) != set(UNIT_MODULES):
            raise RuntimeError("unsupervised transition requires operator review")
        if original_correlation is not None:
            if (record["phase"] != "compatible"
                    or hashlib.sha256(record["token"].encode()).hexdigest() != original_correlation
                    or current_revision(prefix) != record["previous"]
                    or snapshot_units(unit_root) != record["units"]):
                raise RuntimeError("inspected original no longer matches")
        print("watchtower_recovery_phase", record["phase"], flush=True)
        if record["phase"] == "prepared":
            recover_prepared_locked(prefix, record, unit_root)
            return True
        token = record["token"]
        if record["phase"] == "verified":
            # A successful thaw may have lost its acknowledgement. Never
            # refreeze, reselect or restart an already verified runtime.
            revision = record["selected"]
            if current_revision(prefix) != revision:
                raise RuntimeError("verified selection changed")
            transition_locked(prefix, "finish", revision, token, verified=True, unit_root=unit_root)
            return True
        revision = record["previous"]
        retain_journal(prefix, ".runtime-recovery-receipts")
        if (record["phase"] == "compatible" and current_revision(prefix) == revision
                and snapshot_units(unit_root) == record["units"]):
            # The original runtime may have stayed live or already been
            # restored. The same finish path proves manifests, processes,
            # HTTP health and absence of fences before archiving.
            transition_locked(prefix, "finish", revision, token, verified=True, unit_root=unit_root)
            return True
        if original_correlation is not None:
            raise RuntimeError("inspected original changed during recovery")
        transition_locked(prefix, "rollback", revision, token, unit_root=unit_root)
        print("watchtower_recovery_step restored_pointer_and_units", flush=True)
        try:
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=15)
            subprocess.run(["/usr/bin/python3", "-IB", "/usr/local/libexec/gway-mcp-writer-policy",
                            "--restore", "gateway", "link"], check=True, timeout=20)
            for name in UNIT_MODULES:
                subprocess.run(["/usr/bin/systemctl", "restart", name], check=True, timeout=25)
            transition_locked(prefix, "finish", revision, token, verified=True, unit_root=unit_root)
        except Exception:
            recovery_receipt(token, "rollback_unhealthy")
            raise
        recovery_receipt(token, "rollback_healthy")
        return True


def recovery_receipt(token, result):
    # Preserve any earlier receipt from the Ansible rescue path.
    receipt = Path("/var/lib/gway-mcp-deploy/receipts") / (token + "-rollback.json")
    if not os.path.lexists(receipt):
        subprocess.run(["/usr/bin/python3", "-I", "/usr/local/libexec/gway-mcp-recovery-receipt",
                        "--correlation-id", token, "--stage", "rollback", "--rollback", result],
                       check=True, timeout=25)


def supervisor_phase(phase):
    """Emit only fixed, per-attempt progress markers to the supervisor journal."""
    attempt = os.environ.get("GWAY_MCP_TRANSACTION_ATTEMPT", "")
    if TOKEN.fullmatch(attempt) and phase in (
            "configuration", "admission", "checkout", "ansible", "cleanup", "postcheck", "complete"):
        SUPERVISOR_PHASE.set(phase)
        line = f"gway_mcp_transaction {attempt} {phase}"
        if not deployment_event(line) and phase in ("configuration", "admission", "checkout", "ansible"):
            raise RuntimeError("selected Watchtower journal unavailable before publication")
        print(line, flush=True)
    elif os.environ.get("GWAY_MCP_DEPLOY_EVENTS") == "1":
        raise ValueError("invalid supervisor event identity")


def supervised_deploy(source, revision, lock_path, owner_uid):
    """Run a pinned local Ansible transaction independent of the SSH caller."""
    supervisor_phase("admission")
    if os.geteuid() != owner_uid or owner_uid == 0 or not SHA.fullmatch(revision):
        raise PermissionError("supervised deployment requires the configured operator and exact revision")
    with existing_deployment_lock(lock_path, owner_uid) as deploy_fd:
        journal = WATCHTOWER_ROOT / JOURNAL
        if os.path.lexists(journal):
            raise RuntimeError("unfinished Watchtower transaction requires recovery")
        supervisor_phase("checkout")
        with tempfile.TemporaryDirectory(prefix="gway-mcp-transaction-") as temp:
            checkout = Path(temp) / "source"
            subprocess.run(["git", "clone", "--no-local", "--no-checkout", "--",
                            str(source.resolve()), str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "checkout", "--detach", revision], check=True)
            actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
            if actual != revision:
                raise RuntimeError("supervised checkout revision mismatch")
            SUPERVISOR_PHASE.set("publication")
            # Re-read current after fd handoff, immediately before publication.
            subprocess.run(["/usr/bin/python3", "-IB", str(checkout / "scripts/backend_publication.py"),
                            "watchtower", revision], cwd=checkout, check=True)
            supervisor_phase("ansible")
            import runpy
            helper = checkout / "scripts/ansible_transaction.py"
            publish = runpy.run_path(str(helper))["publish"]
            env = os.environ.copy()
            if env.get("GWAY_MCP_DEPLOY_EVENTS") == "1":
                callbacks = str(checkout / "scripts/watchtower_callbacks")
                if env.get("ANSIBLE_CALLBACK_PLUGINS"):
                    callbacks += os.pathsep + env["ANSIBLE_CALLBACK_PLUGINS"]
                env["ANSIBLE_CALLBACK_PLUGINS"] = callbacks
                env["GWAY_MCP_EVENT_REVISION"] = revision
            publish(["/usr/bin/python3", "-IB", str(helper),
                            str(deploy_fd), "0", "ansible-playbook", str(checkout / "ansible/playbooks/watchtower-mcp.yml"),
                            "-i", "localhost,", "-c", "local", "-e", "mcp_supervised=true"],
                    deploy_fd, cwd=checkout, env=env)
            supervisor_phase("cleanup")
        supervisor_phase("postcheck")
        if os.path.lexists(journal):
            raise RuntimeError("Ansible returned with unfinished Watchtower transaction")
        supervisor_phase("complete")


def reconcile_abandoned_preparation(prefix, unit_root):
    """Recover only a proven original-runtime preparation under its existing lock.

    The caller must own the ordinary deployment lock. Other phases require
    their own verified lifecycle recovery; never infer a rollback here.
    """
    with transition_lock(prefix):
        record = read_journal(prefix)
        if record is None:
            return False
        if (record["phase"] != "prepared" or not record.get("supervised")
                or set(record["units"]) != set(UNIT_MODULES)):
            raise RuntimeError("unfinished transition requires phase-specific recovery")
        recover_prepared_locked(prefix, record, unit_root)
        return True


def supersede_prepared(prefix, revision, unit_root):
    """Retain an untouched failed preparation before a different reviewed release."""
    with transition_lock(prefix):
        record = read_journal(prefix)
        if record is None:
            return
        if revision in (record["previous"], record["target"]):
            raise RuntimeError("superseding revision must differ from both recorded releases")
        verify_release(prefix, revision)
        validate_untouched_preparation(prefix, record, unit_root)
        verify_processes(prefix, record["previous"], unit_root)
        archive_preparation(prefix)


def gateway_generation(prefix, revision):
    """Verify the current managed gateway generation, not an age-only guess."""
    import pwd
    import time
    from datetime import datetime, timezone, timedelta

    def show():
        result = subprocess.run(["/usr/bin/systemctl", "show", "gway-mcp-gateway.service",
            "-p", "MainPID", "-p", "ExecMainStartTimestamp", "-p", "ExecMainStartTimestampMonotonic",
            "-p", "ActiveState", "-p", "KillMode", "-p", "FragmentPath", "-p", "User", "-p", "ControlGroup"],
            env={**os.environ, "TZ": "UTC", "LC_ALL": "C"}, capture_output=True,
            text=True, check=True, timeout=5)
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    p = show()
    if (p.get("ActiveState") != "active" or p.get("KillMode") != "control-group"
            or p.get("FragmentPath") != str(UNIT_ROOT / "gway-mcp-gateway.service")
            or p.get("User") != "gway-mcp-gateway"
            or p.get("ControlGroup") != "/system.slice/gway-mcp-gateway.service"):
        raise RuntimeError("managed gateway generation not proven")
    pid = int(p["MainPID"])
    if pid <= 1 or current_revision(prefix) != revision:
        raise RuntimeError("gateway original selection changed")
    proc = Path("/proc") / str(pid)
    started = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
    argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    launchers = [os.fsencode(prefix / "current/run.py"),
                 os.fsencode(prefix / "releases" / revision / "run.py")]
    if (proc.stat().st_uid != pwd.getpwnam("gway-mcp-gateway").pw_uid
            or len(argv) != 10 or argv[:2] != [b"/usr/bin/python3", b"-I"]
            or argv[2] not in launchers
            or argv[3:] != [b"mcp_bearer_gateway", b"--database",
                            b"/var/lib/gway-mcp-auth/credentials.sqlite3",
                            b"--port", b"19010", b"--upstream",
                            b"http://127.0.0.1:19011/mcp"]
            or "0::" + p["ControlGroup"] not in (proc / "cgroup").read_text().splitlines()):
        raise RuntimeError("gateway process identity not proven")
    mono = int(p["ExecMainStartTimestampMonotonic"]) / 1000000
    if mono <= 0 or abs(started / os.sysconf("SC_CLK_TCK") - mono) > 5:
        raise RuntimeError("gateway process start evidence disagrees")
    wall = datetime.strptime(p["ExecMainStartTimestamp"], "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    estimate = datetime.now(timezone.utc) - timedelta(seconds=time.monotonic() - mono)
    if abs((wall - estimate).total_seconds()) > 10 or show() != p:
        raise RuntimeError("gateway clock or generation evidence changed")
    return pid, started, (min(wall, estimate) - timedelta(seconds=60)).replace(microsecond=0).isoformat()


def reconcile_prepared(prefix, revision, token, helper_revision):
    """Use a separately reviewed immutable helper; leave journal intact."""
    with transition_lock(prefix):
        record = read_journal(prefix)
        if (record is None or record["token"] != token or record["target"] != revision
                or record["phase"] != "prepared" or record["selected"] != record["previous"]
                or current_revision(prefix) != record["previous"]):
            raise RuntimeError("not an untouched owned preparation")
        for rev, digest in record["digests"].items():
            if verify_release(prefix, rev) != digest:
                raise RuntimeError("runtime manifest changed")
        if snapshot_units(UNIT_ROOT) != record["units"]:
            raise RuntimeError("original unit snapshot changed")
        owner = gate_call(prefix, record, "owner")
        if owner.get("frozen") is not False or owner.get("auxiliary") != record["auxiliary"]:
            raise RuntimeError("prepared transition has acquired or changed fences")
        verify_release(prefix, helper_revision)
        generation = gateway_generation(prefix, record["previous"])
        result = run_gate_helper(prefix, record, helper_revision, "reconcile-abandoned",
                                 ["--cutoff", generation[2]], timeout=45)
        result.check_returncode()
        after = gateway_generation(prefix, record["previous"])
        if after[:2] != generation[:2] or current_revision(prefix) != record["previous"]:
            raise RuntimeError("gateway generation changed during recovery")
        print(json.dumps(json.loads(result.stdout), sort_keys=True))


def gate_ready(prefix,record):
    report=gate_call(prefix,record,"status")
    return (transition_ready(prefix,record,report)
            and report.get("auxiliary",[])==record["auxiliary"])


def switch_pointer(prefix, revision):
    pending=prefix/".current-new"
    pending.unlink(missing_ok=True)
    pending.symlink_to(Path("releases")/revision)
    pending.replace(prefix/"current")
    sync_directory(prefix)


def transition(prefix, operation, revision, token, **options):
    prefix = Path(prefix)
    with transition_lock(prefix):
        return transition_locked(prefix, operation, revision, token, **options)


def transition_locked(prefix, operation, revision, token, *, previous=None, verified=False,
                      unit_root=None, maintenance_transition=False, supervised=False):
    held = HELD_TRANSITION_LOCK.get()
    if held is None or held[0] != prefix:
        raise RuntimeError("runtime transition lock required")
    if not SHA.fullmatch(revision) or not TOKEN.fullmatch(token):
        raise ValueError("exact revision and token required")
    if supervised and (operation != "begin" or unit_root is None):
        raise ValueError("supervision requires a Watchtower begin operation")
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
        if supervised:
            record["supervised"] = True
        if (profile_ledger_version(prefix / "releases" / previous) == 3
                and profile_ledger_version(prefix / "releases" / revision) != 3):
            raise RuntimeError("memory-aware gateway downgrade refused")
        compatible = compatible_transition(prefix, record)
        if not compatible and not maintenance_transition and not memory_admission_transition(prefix, record):
            raise RuntimeError("incompatible runtime requires explicit maintenance transition")
        if compatible:
            record["phase"] = "compatible"
        owner=gate_call(prefix,record,"owner")
        if owner.get("frozen") is not False:
            raise RuntimeError("unowned runtime fence; explicit recovery required")
        if supervised and (type(owner.get("auxiliary")) is not list
                or any(name not in ("coordination", "coordination_canary") for name in owner["auxiliary"])
                or owner["auxiliary"] != sorted(set(owner["auxiliary"]))):
            raise RuntimeError("invalid auxiliary membership evidence")
        record["auxiliary"]=owner.get("auxiliary",[])
        not_ready=owner.get("auxiliary_not_ready", [])
        if (type(not_ready) is not list or any(
                type(name) is not str or name not in record["auxiliary"]
                or name not in ("coordination", "coordination_canary")
                for name in not_ready)):
            raise RuntimeError("invalid auxiliary preflight evidence")
        if not compatible and not_ready:
            raise RuntimeError("auxiliary preflight blocked: " + ", ".join(sorted(set(not_ready))))
        write_journal(prefix,record)
    elif record is None or record["token"]!=token:
        raise RuntimeError("runtime transition ownership mismatch")
    if revision not in (record["previous"],record["target"]) or current not in (record["previous"],record["target"]):
        raise RuntimeError("runtime transition revision mismatch")
    validate_runtime_manifests(prefix, record)
    if record.get("supervised") and unit_root is None:
        raise RuntimeError("supervised Watchtower transition requires service evidence")
    live = record["phase"] == "compatible"
    if live and not compatible_transition(prefix, record):
        raise RuntimeError("live package compatibility changed")
    if record.get("supervised") and live and operation != "begin":
        if prepared_owner(prefix, record)["frozen"]:
            raise RuntimeError("unexpected fence on compatible transition")
    if (record.get("supervised") and record["phase"] in ("prepared", "frozen")
            and compatible_transition(prefix, record)):
        raise RuntimeError("unexpected fence phase on compatible transition")
    if operation in ("begin","resume"):
        if live:
            if revision != record["target"] or current != record["previous"]:
                raise RuntimeError("compatible preparation requires original pointer")
            return record
        if record["phase"] not in ("prepared","frozen") or revision!=record["target"] or current!=record["previous"]:
            raise RuntimeError("runtime freeze recovery requires original pointer")
        owner=gate_call(prefix,record,"owner")
        if owner.get("auxiliary",[])!=record["auxiliary"]:
            raise RuntimeError("auxiliary ledger membership changed")
        try:
            report=gate_call(prefix,record,"freeze")
        except GateCallError as exc:
            # Only a confirmed helper rejection is safe to compensate here.
            # Timeout, malformed output, lost response or unknown ownership
            # may mean a helper is still active: retain the durable journal.
            confirmed = (str(exc) == "watchtower_gate freeze auxiliary_freeze_failed"
                         or str(exc).startswith("watchtower_gate freeze drain_blocked "))
            if operation == "begin" and unit_root is not None and confirmed:
                try:
                    recover_prepared_locked(prefix, record, unit_root)
                except Exception:
                    raise GateCallError("watchtower_gate freeze preactivation_recovery_failed") from None
                raise GateCallError(str(exc) + " recovered") from None
            raise
        if (not transition_ready(prefix,record,report)
                or report.get("auxiliary",[])!=record["auxiliary"]):
            raise RuntimeError("gateway drain evidence incomplete")
        record["phase"]="frozen"
        write_journal(prefix,record)
    elif operation in ("activate","rollback"):
        expected=record["target"] if operation=="activate" else record["previous"]
        if (not live and record["phase"]!="frozen") or revision!=expected:
            raise RuntimeError("runtime transition not frozen or compatible, or wrong target")
        if not live and not gate_ready(prefix,record):
            raise RuntimeError("gateway drain evidence incomplete")
        if record.get("supervised") and operation == "rollback":
            # Validate every path and snapshot before the first write. An
            # interrupted restore may leave a mix of original and target units.
            for name, saved in record["units"].items():
                original = base64.b64decode(saved, validate=True)
                installed = unit_bytes(unit_root, name)
                candidate = prefix / "releases" / record["target"] / "deploy/mcp-bearer" / name
                if (len(original) > 32768 or
                        (installed != original and installed != candidate.read_bytes())):
                    raise RuntimeError("unrecognized service unit during rollback")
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
        if record.get("supervised"):
            verify_watchtower_http()
            verify_processes(prefix, revision, unit_root)
            # Check both the selected runtime and the gate helper before
            # advancing the journal or releasing any existing fence.
            validate_runtime_manifests(prefix, record)
            if current_revision(prefix) != revision:
                raise RuntimeError("runtime selection changed during verification")
        if live and not record.get("supervised"):
            # There is no maintenance gate to release, including after a
            # lost acknowledgement. Leave all existing fences untouched.
            (prefix/JOURNAL).unlink()
            sync_directory(prefix)
            return record
        if live or record["phase"]=="frozen":
            if not live and not gate_ready(prefix,record):
                raise RuntimeError("gateway drain evidence incomplete")
            record.update(phase="verified",selected=revision)
            write_journal(prefix,record)
        elif record["phase"]!="verified" or record["selected"]!=revision:
            raise RuntimeError("runtime verification phase mismatch")
        if record.get("supervised") and compatible_transition(prefix, record):
            # A compatible transaction never acquired a fence.
            if prepared_owner(prefix, record)["frozen"]:
                raise RuntimeError("unexpected fence on compatible transition")
            archive_preparation(prefix, completed=True)
            # Only first-pass forward completion, never a verified-phase
            # retry, rollback or same-revision reconciliation.
            if live and revision == record["target"] and revision != record["previous"]:
                print("compatible_archived", record["previous"], revision)
            return record
        # Crash after thaw but before unlink: do not reacquire the gate
        # or move the pointer; finish only the same verified selection.
        owner=gate_call(prefix,record,"owner")
        if owner.get("auxiliary",[])!=record["auxiliary"]:
            raise RuntimeError("auxiliary ledger membership changed")
        if owner.get("frozen") is True:
            result=gate_call(prefix,record,"thaw")
            if record.get("supervised") and result.get("thawed") is not True:
                raise RuntimeError("missing thaw acknowledgement")
            if result.get("auxiliary",[])!=record["auxiliary"]:
                raise RuntimeError("auxiliary ledger membership changed")
        elif owner.get("frozen") is not False:
            raise RuntimeError("invalid gate ownership evidence")
        if record.get("supervised"):
            if prepared_owner(prefix, record)["frozen"]:
                raise RuntimeError("admission still fenced after verification")
            archive_preparation(prefix, completed=True)
        else:
            (prefix/JOURNAL).unlink()
            sync_directory(prefix)
    else:
        raise ValueError("invalid runtime transition operation")
    return record


def local_service(action):
    """Operate only the existing gway-001 user MCP service."""
    import pwd
    user = pwd.getpwnam("arthe")
    runtime = "/run/user/" + str(user.pw_uid)
    argv = ["/usr/bin/sudo", "-n", "-H", "-u", "arthe", "/usr/bin/env",
            "XDG_RUNTIME_DIR=" + runtime,
            "DBUS_SESSION_BUS_ADDRESS=unix:path=" + runtime + "/bus",
            "/usr/bin/systemctl", "--user"]
    name = "gway-remote-mcp.service"
    if action == "show":
        result = subprocess.run(argv + ["show", name, "-p", "ActiveState",
            "-p", "MainPID", "-p", "ControlPID", "-p", "KillMode", "-p", "FragmentPath"],
            capture_output=True, text=True, check=True, timeout=5)
        props = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if (props.get("FragmentPath") != str(Path(user.pw_dir) / ".config/systemd/user" / name)
                or props.get("KillMode") != "control-group"):
            raise RuntimeError("unexpected local MCP service contract")
        return props
    if action not in ("stop", "start"):
        raise ValueError("unsupported local service operation")
    subprocess.run(argv + [action, name], check=True, timeout=25)


def stop_local():
    local_service("stop")
    state = local_service("show")
    if (state.get("ActiveState") != "inactive" or state.get("MainPID") != "0"
            or state.get("ControlPID") != "0"):
        raise RuntimeError("local MCP service did not stop")


def verify_local(prefix, revision, *, legacy=False):
    """Verify process and HTTP health and return the initial service snapshot."""
    import pwd
    import time
    import urllib.request
    import urllib.error
    state = local_service("show")
    pid = int(state.get("MainPID", "0"))
    if state.get("ActiveState") != "active" or pid <= 1 or current_revision(prefix) != revision:
        raise RuntimeError("local MCP service not active on selected release")
    proc = Path("/proc") / str(pid)
    def start_time():
        return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]

    start = start_time()
    owner = pwd.getpwnam("arthe").pw_uid
    expected = os.fsencode(prefix / "releases" / revision / "run.py")
    alias = os.fsencode(prefix / "current/run.py")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        if (start_time() != start or current_revision(prefix) != revision):
            raise RuntimeError("local MCP process changed during verification")
        if proc.stat().st_uid != owner:
            raise RuntimeError("local MCP process owner does not match the service")
        if len(argv) == 4 and argv[:2] == [b"/usr/bin/python3", b"-I"] and argv[3] == b"mcp_http":
            # Legacy rollback can use the old immutable launcher through current.
            if argv[2] == expected or (legacy and argv[2] == alias):
                break
            if argv[2] != alias:
                raise RuntimeError("local MCP process revision not proven: unexpected launcher")
        # Type=simple may expose the same PID before its first exec, as well as
        # the current alias before it pins the immutable path. Neither is proof.
        # Only retry within this deadline while process identity and selection agree.
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.05, remaining))
    else:
        raise RuntimeError("local MCP launcher did not pin the selected revision in time")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(5):
        try:
            with opener.open("http://127.0.0.1:8770/mcp", timeout=2):
                raise RuntimeError("local MCP accepted unauthenticated GET")
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise
            break
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.5)
    if (local_service("show").get("MainPID") != str(pid)
            or start_time() != start
            or current_revision(prefix) != revision):
        raise RuntimeError("local MCP process changed during verification")
    return state


def require_local_release(prefix, revision, digest):
    if verify_release(prefix, revision) != digest:
        raise RuntimeError("local release manifest changed")


def require_local_transition(prefix, record, selected):
    if current_revision(prefix) != selected or read_journal(prefix, local=True) != record:
        raise RuntimeError("local activation changed during verification")


def require_local_activation(prefix, record, revision, state):
    final = local_service("show")
    if (state.get("ActiveState") != "active" or state.get("ControlPID") != "0"
            or int(state.get("MainPID", "0")) <= 1
            or final.get("ActiveState") != "active" or final.get("ControlPID") != "0"
            or final.get("MainPID") != state["MainPID"]):
        raise RuntimeError("local activation changed during verification")
    require_local_transition(prefix, record, revision)


def finish_local(prefix, record, state):
    """Publish a rollback target only if both releases and the activation still agree."""
    previous = record["previous"]
    require_local_release(prefix, previous, record["digests"][previous])
    require_local_activation(prefix, record, record["target"], state)
    pending = prefix / ".previous-new"
    pending.unlink(missing_ok=True)
    pending.symlink_to(Path("releases") / record["previous"])
    pending.replace(prefix / "previous")
    sync_directory(prefix)
    (prefix / JOURNAL).unlink()
    sync_directory(prefix)


def resume_local_rollback(prefix, record):
    """Finish only the recorded restoration. Never grant candidate success."""
    previous = record["previous"]
    digest = record["digests"][previous]
    require_local_release(prefix, previous, digest)
    state = local_service("show")
    if (state.get("ActiveState") == "inactive" and state.get("MainPID") == "0"
            and state.get("ControlPID") == "0"):
        selected = current_revision(prefix)
        if selected not in (previous, record["target"]) or read_journal(prefix, local=True) != record:
            raise RuntimeError("local rollback changed during recovery")
        if selected != previous:
            switch_pointer(prefix, previous)
        local_service("start")
        state = local_service("show")
    finish_local_rollback(prefix, record, state)
    raise RuntimeError("local rollback verified, candidate deployment failed")


def finish_local_rollback(prefix, record, state, *, legacy=False):
    """Clear rollback evidence only after stable restoration of the original."""
    previous = record["previous"]
    if (current_revision(prefix) != previous or state.get("ActiveState") != "active"
            or state.get("ControlPID") != "0" or int(state.get("MainPID", "0")) <= 1):
        raise RuntimeError("ambiguous local rollback")
    if legacy:
        verify_local(prefix, previous, legacy=True)
    else:
        verify_local(prefix, previous)
    require_local_release(prefix, previous, record["digests"][previous])
    final = local_service("show")
    if (final.get("ActiveState") != "active" or final.get("ControlPID") != "0"
            or final.get("MainPID") != state["MainPID"] or current_revision(prefix) != previous
            or read_journal(prefix, local=True) != record):
        raise RuntimeError("local rollback changed during recovery")
    (prefix / JOURNAL).unlink()
    sync_directory(prefix)


def local_converge(prefix, revision):
    """Separate local service lifecycle; never use a Watchtower ledger gate."""
    import uuid
    with transition_lock(prefix):
        record = read_journal(prefix, local=True)
        current = current_revision(prefix)
        if record is None:
            if current is None:
                raise RuntimeError("existing local runtime required")
            if current == revision:
                digest = verify_release(prefix, revision)
                state = verify_local(prefix, revision, legacy=True)
                require_local_release(prefix, revision, digest)
                require_local_activation(prefix, None, revision, state)
                return
            if local_service("show").get("ActiveState") != "active":
                raise RuntimeError("existing active local MCP service required")
            record = {"token": uuid.uuid4().hex, "previous": current, "target": revision,
                      "digests": {r: verify_release(prefix, r, sync=True) for r in (current, revision)},
                      "phase": "prepared", "selected": current, "units": {}, "auxiliary": []}
            write_journal(prefix, record)
        if (record["phase"] not in ("prepared", "local_rollback") or record["units"] or record["auxiliary"]
                or record["target"] != revision or current not in (record["previous"], revision)):
            raise RuntimeError("different local transition requires explicit recovery")
        if record["phase"] == "local_rollback":
            return resume_local_rollback(prefix, record)
        for rev, digest in record["digests"].items():
            require_local_release(prefix, rev, digest)
        if current == revision:
            # The prior process may have died after start but before journal
            # cleanup. Do not turn incomplete proof into another activation.
            state = local_service("show")
            if state.get("ControlPID") != "0" or record["previous"] == revision:
                raise RuntimeError("ambiguous local activation")
            if state.get("ActiveState") == "active":
                if int(state.get("MainPID", "0")) <= 1:
                    raise RuntimeError("ambiguous local activation")
                verify_local(prefix, revision)
                require_local_release(prefix, revision, record["digests"][revision])
                finish_local(prefix, record, state)
                return
            if state.get("ActiveState") != "inactive" or state.get("MainPID") != "0":
                raise RuntimeError("ambiguous local activation")
        require_local_transition(prefix, record, current)
        try:
            stop_local()
            require_local_transition(prefix, record, current)
            switch_pointer(prefix, revision)
            current = revision
            local_service("start")
            state = local_service("show")
            verify_local(prefix, revision)
            require_local_release(prefix, revision, record["digests"][revision])
        except Exception:
            # Persist the direction before any compensating service change.
            require_local_transition(prefix, record, current)
            rollback = dict(record, phase="local_rollback")
            write_journal(prefix, rollback)
            stop_local()
            previous = record["previous"]
            require_local_release(prefix, previous, record["digests"][previous])
            require_local_transition(prefix, rollback, current)
            switch_pointer(prefix, previous)
            local_service("start")
            finish_local_rollback(prefix, rollback, local_service("show"), legacy=True)
            raise
        finish_local(prefix, record, state)


def stage(source, revision, prefix, *, stage_only=False):
    # Only staging needs checkout code. The installed recovery supervisor
    # remains standalone and can reconcile without a checkout or imports.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # Watchtower's checkout belongs to the unprivileged supervisor, but
    # Ansible runs this import as root. Never leave root-owned bytecode in
    # that checkout (Python -I alone does not disable bytecode writes).
    prior_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        from gway_remote import release_artifacts as artifacts
    finally:
        sys.dont_write_bytecode = prior_bytecode
    roots = ("gway_remote", "deploy/mcp-bearer")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("An exact 40-character reviewed commit SHA is required")
    revision, archive = artifacts.committed_archive(source, revision, roots=roots)
    files = artifacts.archive_files(archive, roots=roots)
    prefix = Path(prefix)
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
        for name, payload in files.items():
            target = candidate / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            for directory in target.parents:
                directory.chmod(0o755)
                if directory == candidate:
                    break
            target.write_bytes(payload)
            target.chmod(0o644)
        (candidate / "run.py").write_text(LAUNCHER)
        (candidate / "run.py").chmod(0o644)
        (candidate / "manifest.json").write_bytes(artifacts.manifest_bytes(
            revision, {**files, "run.py": (candidate / "run.py").read_bytes()}))
        (candidate / "manifest.json").chmod(0o644)
        subprocess.run(["/usr/bin/python3", "-I", str(candidate / "run.py"), "--check"], check=True)
        if release.is_symlink():
            raise ValueError("Existing release must not be a symlink")
        if release.exists():
            expected = {str(p.relative_to(candidate)): p.read_bytes()
                        for p in candidate.rglob("*") if p.is_file()}
            paths = [release, *release.rglob("*")]
            unsafe = any(not (stat.S_ISDIR(p.lstat().st_mode) or stat.S_ISREG(p.lstat().st_mode))
                         or p.lstat().st_uid != os.geteuid()
                         or (p.lstat().st_mode & 0o777) != (0o755 if p.is_dir() else 0o644)
                         for p in paths)
            if unsafe:
                raise ValueError("Existing immutable release differs; refusing replacement")
            observed = {str(p.relative_to(release)): artifacts.protected_file(p, os.geteuid())
                        for p in paths if p.is_file()}
            if expected != observed:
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--revision")
    parser.add_argument("--recover-abandoned-preparation", action="store_true")
    parser.add_argument("--reconcile-watchtower", action="store_true")
    parser.add_argument("--inspect-watchtower", action="store_true")
    parser.add_argument("--finish-watchtower-original", metavar="CORRELATION_SHA256")
    parser.add_argument("--supervised", action="store_true")
    parser.add_argument("--supervised-deploy", action="store_true")
    parser.add_argument("--prefix", type=Path, default=Path("/opt/gway-mcp"))
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--operation",choices=("begin","resume","activate","rollback","finish","abort-prepared","reconcile-prepared","supersede-prepared","recover-prepared"))
    parser.add_argument("--local-converge", action="store_true")
    parser.add_argument("--helper-revision")
    parser.add_argument("--previous")
    parser.add_argument("--token")
    parser.add_argument("--verified",action="store_true")
    parser.add_argument("--maintenance-transition", action="store_true",
                        help="explicitly authorize an incompatible runtime transition")
    args = parser.parse_args()
    if args.finish_watchtower_original is not None:
        correlation = args.finish_watchtower_original
        if (os.geteuid() != 0 or args.prefix != WATCHTOWER_ROOT
                or len(sys.argv) != 3 or not re.fullmatch(r"[0-9a-f]{64}", correlation)):
            parser.error("standalone Watchtower original recovery requires the inspected correlation")
        try:
            lock, uid = configured_deployment_lock(Path("/etc/gway-remote/watchtower-recovery.json"))
            with existing_deployment_lock(lock, uid):
                finished = reconcile_watchtower(WATCHTOWER_ROOT, UNIT_ROOT,
                                               original_correlation=correlation)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError):
            print("Watchtower original recovery unresolved; retained evidence requires inspection",
                  file=sys.stderr)
            raise SystemExit(1) from None
        if not finished:
            print("Watchtower original recovery found no journal", file=sys.stderr)
            raise SystemExit(1)
        print("Watchtower verified original recovery archived")
        return
    if args.inspect_watchtower:
        if (os.geteuid() != 0 or args.prefix != WATCHTOWER_ROOT or len(sys.argv) != 2):
            parser.error("standalone Watchtower inspection requires the existing administrator")
        print(json.dumps(inspect_watchtower(WATCHTOWER_ROOT, UNIT_ROOT,
              Path("/etc/gway-remote/watchtower-recovery.json")), sort_keys=True))
        return
    if args.supervised and args.operation != "begin":
        parser.error("supervision applies only to begin")
    if args.recover_abandoned_preparation or args.reconcile_watchtower or args.supervised_deploy:
        if sum((args.recover_abandoned_preparation, args.reconcile_watchtower, args.supervised_deploy)) != 1:
            parser.error("select exactly one supervisor operation")
        if args.supervised_deploy:
            if (not args.revision or args.prefix != Path("/opt/gway-mcp") or args.operation
                    or args.stage_only or args.local_converge or args.token or args.previous
                    or args.verified or args.helper_revision or args.maintenance_transition):
                parser.error("standalone supervised deployment requires exact revision")
            state = SUPERVISOR_PHASE.set("configuration")
            try:
                supervisor_phase("configuration")
                lock, uid = configured_deployment_lock(Path("/etc/gway-remote/watchtower-recovery.json"))
                supervised_deploy(args.source, args.revision, lock, uid)
            except Exception as error:
                supervisor_failure(args.revision, error)
                raise
            finally:
                SUPERVISOR_PHASE.reset(state)
            return
        if (os.geteuid() != 0 or args.prefix != Path("/opt/gway-mcp")
                or args.revision or args.operation or args.stage_only or args.local_converge
                or args.token or args.previous or args.verified or args.helper_revision
                or args.maintenance_transition):
            parser.error("standalone root-owned preparation recovery required")
        lock, uid = configured_deployment_lock(
            Path("/etc/gway-remote/watchtower-recovery.json"))
        if args.reconcile_watchtower:
            with existing_deployment_lock(lock, uid):
                reconcile_watchtower(args.prefix, UNIT_ROOT)
        else:
            reconcile_with_deployment_lock(args.prefix, UNIT_ROOT, lock, uid)
        return
    if not args.revision:
        parser.error("--revision is required")
    if args.maintenance_transition and args.operation != "begin":
        parser.error("maintenance authorization applies only to begin")
    if args.local_converge:
        import socket
        if (os.geteuid() != 0 or socket.gethostname() != "gway-001"
                or args.prefix != Path("/opt/gway-mcp") or args.operation or args.stage_only
                or args.token or args.previous or args.verified):
            parser.error("local convergence requires the attested existing gway-001 service")
        stage(args.source, args.revision, args.prefix, stage_only=True)
        local_converge(args.prefix, args.revision)
    elif args.operation == "supersede-prepared":
        if (os.geteuid() != 0 or args.prefix != Path("/opt/gway-mcp")
                or args.stage_only or args.token or args.previous or args.verified
                or args.helper_revision):
            parser.error("root and exact staged superseding release required")
        supersede_prepared(args.prefix, args.revision, UNIT_ROOT)
    elif args.operation:
        if os.geteuid()!=0 or args.stage_only or args.token is None:
            parser.error("root, token and explicit transition operation required")
        if args.operation == "reconcile-prepared":
            if not args.helper_revision or not SHA.fullmatch(args.helper_revision):
                parser.error("exact separately reviewed helper revision required")
            reconcile_prepared(args.prefix, args.revision, args.token, args.helper_revision)
        elif args.operation == "recover-prepared":
            recover_prepared(args.prefix, args.revision, args.token, UNIT_ROOT)
        elif args.operation == "abort-prepared":
            abort_prepared(args.prefix, args.revision, args.token, UNIT_ROOT)
        else:
            transition(args.prefix,args.operation,args.revision,args.token,
                       previous=args.previous,verified=args.verified,unit_root=UNIT_ROOT,
                       maintenance_transition=args.maintenance_transition, supervised=args.supervised)
    else:
        stage(args.source, args.revision, args.prefix, stage_only=args.stage_only)


if __name__ == "__main__":
    try:
        main()
    except GateCallError as exc:
        raise SystemExit(str(exc)) from None
