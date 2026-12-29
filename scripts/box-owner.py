"""Fixed Box archive operations for the existing authenticated administrator on 001."""
import contextlib
import fcntl
import grp
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import time

REMOTE = "arthexis/gway-remote"
BOX = "bc8a7338d728545ed04828bebe7d9df4d4f16546"
UNIT = "gway-box-owner-once.service"
DEST = Path("/etc/systemd/system") / UNIT
RUNTIME = Path("/opt/gway-box")
AUTHORITY = Path("/etc/gway-box/recovery-run-authority.json")
STATE = Path("/var/lib/gway-box-opportunities")
REVIEW = Path("/etc/gway-box/owner-once-review.json")
UNIT_BYTES = "[Unit]\nDescription=Box 001 single authorized manual recovery copy\nConditionHost=gway-001\nConditionPathExists=/etc/gway-box/recovery-run-authority.json\n\n[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\nStateDirectory=gway-box-owner-once\nStateDirectoryMode=0700\nExecStart=/usr/bin/python3 -IB /opt/gway-box/scripts/recovery-installed.py --owner-once\nTimeoutStartSec=infinity\nRestart=no\n".encode("ascii")
# Git blob identities from the independent, CI-verified Box #204 tree.
BLOBS = {
    "owners/components/root.py": "e569db52f1a7461ed75a5c95b2ed11e08f2ebb9c",
    "owners/components/media.py": "a8e1fa8cbb81e34f15d0bcedaf88467e104ecb5f",
    "owners/components/group-adapters.py": "5d14998fc83814cba41cc77a59509ea2e78ed622",
    "scripts/gway-box.py": "ceb893d57af7fdc3ccaf7f88c8114268f1e900b3",
    "scripts/recovery-timer.py": "7df2c4a89b2b1153807669d80b8796fde7ce5f73",
    "scripts/recovery-opportunity.py": "7df2c4a89b2b1153807669d80b8796fde7ce5f73",
    "scripts/recovery-schedule.py": "94f309326d5fda31dc3a54b59828811a56cddc4a",
    "scripts/recovery-policy.py": "241ade0095febfc5ac0e4545e295231974b02e6a",
    "scripts/recovery-owner-reservation.py": "a47642efae6375c49a6dee8194948b03dce95773",
    "scripts/shared-maintenance-lock.py": "1c35f3a5ca6391a6c85a4465497af0682857cfce",
    "scripts/recovery-system-admission.py": "f50eb55ea5732a54bf2c720c0f2a6b4b1c4c9dca",
    "scripts/recovery-systemd.py": "b1d7d102a2663a66c85fcf693409d4cda143a9ea",
    "scripts/recovery-quiescence.py": "7580ddcec5993b48a74d308a6e1dfee1c1d74121",
    "scripts/recovery-selected-stage.py": "fcab86a7b7d519d785fe54aa5a78d50cee0379e9",
    "scripts/recovery-supervisor.py": "98772b777d2030433b0169a3e8b90e200a93b85d",
    "scripts/recovery-selection.py": "7d08bfc1cc618234c3839b882cecdd68cf3afb10",
    "scripts/recovery-inventory.py": "2d2e002306ecd1d29c7b0cfbe61f76376a0020c7",
    "scripts/verify-recovery-contract.py": "535903d1fea2201963650828f4d4ad49d82c8d6d",
    "scripts/verify-offline-bundle.py": "2830cb1205e6f8974b10b84e1556f6c9c7931d66",
    "scripts/build-offline-bundle.py": "0c693706b7dd75d0c55c7b7aa3266b5f928b5e47",
    "scripts/capture-stable-resource.py": "377aef8db60fb55c700d1d9e49f721f7eb74367e",
    "scripts/restore-worktree.py": "7a6c4de0a09eb4cbb5d2e76edc713f0d9ddca838",
    "scripts/snapshot-sqlite.py": "77e2f0f6562c3afcc65943afb683c79a64e56225",
    "scripts/restore-sqlite.py": "aa53149594b159af248861cc0ab779c5ad7c4b0e",
    "scripts/snapshot-postgresql.py": "d19a62b626870587d93b2f3533fae333842c9406",
    "scripts/recovery-media.py": "3a891fa0c5e7db866c117b538a51b72873cbb048",
    "scripts/recovery-card-writer.py": "ac17d150dbb4c647f12b936b9cc2e2cc43648b39",
    "scripts/recovery-journal.py": "81c0a88432a6ea25bc56655c84c9059573b8ebd2",
    "scripts/recovery-owner-bridge.py": "bd00ba3d4c6d92bbde09c47d797d062b23385859",
    "scripts/recovery-assembly.py": "15a5fa28d7b164902f4f84c3cae8225bdb2def6e",
    "scripts/recovery-coordinator.py": "a76571570ea7637d498ebe79dd6c86cd456de7f5",
    "scripts/recovery-installed.py": "9f60d17fb7d5ac887bdc00414531a4ad2cfd7619",
    "scripts/recovery-notices.py": "dbe7889c28ace387563e1e67c3585528097a7512",
    "scripts/recovery-audit.py": "0f8e38df426757f1270f7016cacab8a4d6d362a5",
    "scripts/recovery-generation.py": "f128ca9d9cb291bbbe17955805d7764fa34da064",
    "scripts/recovery-base.py": "d7b92cf543088ce26a59311a3d3d6eb8e022f1a8",
    "docs/recovery/policy-v1.schema.json": "80ead9f229717971cf9edcb062a1476ea24a37cc",
    "scripts/recovery-fleet.py": "358e5ca750e5e02cd78bfb873f998f3047b19aff",
    "scripts/recovery_discovery.py": "d191980e56cb9b9586420b37456f834165e6e82b",
    "scripts/recovery_providers.py": "a1a177b6535ddeeacec2f263235a5d5fe6fc8969"
}


def require(ok):
    if not ok:
        raise ValueError("owner operation refused")


def protected(path, directory=False):
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        require(info.st_uid == 0 and not info.st_mode & 0o022)
        if parent != path or directory:
            require(stat.S_ISDIR(info.st_mode))
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)


def module(path):
    protected(path)
    spec = importlib.util.spec_from_file_location("reviewed_owner", path)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def runtime(gate):
    require(set(gate.FILES) == set(BLOBS) and len(BLOBS) == 40)
    for name, expected in BLOBS.items():
        path = RUNTIME / gate.installed_relative(name)
        protected(path)
        gate.file_digest(path, installed=True)
        data = path.read_bytes()
        require(hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == expected)


@contextlib.contextmanager
def stable_runtime(*, mutate=False):
    # Share only the existing Box publication transaction. Never create
    # runner-owned files or change ownership from this owner process.
    owner = pwd.getpwnam("arthe")
    lock = Path(owner.pw_dir) / ".local/state/gway-box/runtime-publication.lock"
    require(lock.resolve(strict=True) == lock)
    fd = os.open(lock, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner.pw_uid
                and info.st_nlink == 1 and not info.st_mode & 0o077)
        fcntl.flock(fd, (fcntl.LOCK_EX if mutate else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        require(os.path.samestat(info, lock.lstat()))
        yield
    finally:
        os.close(fd)


def publish(path, data, mode, *, reader_gid=None):
    protected(path.parent, directory=True)
    pending = path.with_name(path.name + ".owner-pending")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        if reader_gid is not None:
            os.fchown(stream.fileno(), -1, reader_gid)
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    os.link(pending, path, follow_symlinks=False)
    pending.unlink()
    sync(path.parent)
    return path.lstat()


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ctl(*args, wait=False):
    return subprocess.run(["/usr/bin/systemctl", *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                          timeout=None if wait else 15, check=not wait, text=True)


def unit_state():
    protected(DEST)
    require(DEST.read_bytes() == UNIT_BYTES)
    fields = "LoadState,FragmentPath,DropInPaths,NeedDaemonReload,UnitFileState,ActiveState,Job,PrivateMounts,MountFlags"
    state = dict(line.split("=", 1) for line in
                 ctl("show", "--all", "--property=" + fields, UNIT).stdout.splitlines())
    require(state["LoadState"] == "loaded" and state["FragmentPath"] == str(DEST)
            and state["DropInPaths"] == "" and state["NeedDaemonReload"] == "no"
            and state["PrivateMounts"] == "no" and state["MountFlags"] == ""
            and state["UnitFileState"] == "static" and state["Job"] in ("", "0"))
    return state["ActiveState"]


def enabled(base):
    try:
        (base / "disabled").lstat()
    except FileNotFoundError:
        return
    raise PermissionError("owner revoked receiver")


CANDIDATE = Path("/etc/gway-box/owner-delegation-candidate.json")
DELEGATION = Path("/etc/gway-box/owner-delegation.json")
class ReviewError(Exception):
    """Fixed operator guidance only."""


def archive_previous(box, claim, after_incomplete=None):
    """Preserve a matched terminal attempt before a new explicit dispatch."""
    paths = (AUTHORITY, claim, box.PILOT_STATE)
    if not any(os.path.lexists(path) for path in paths):
        require(after_incomplete is None)
        return
    require(unit_state() == "inactive")
    require(all(os.path.lexists(path) for path in paths)
            and os.path.lexists(box.PILOT_STATE / "terminal.json"))
    box._archive_inputs()
    protected(box.PILOT_STATE, directory=True)
    require(not any(os.path.lexists(box.PILOT_STATE / name) for name in
                    ("consumed.json.pending", "terminal.json.pending")))
    def record(path):
        protected(path)
        return box._parse(box._read(path, uid=0, private=True))
    active = record(claim)
    authority = record(AUTHORITY)
    terminal = record(box.PILOT_STATE / "terminal.json")
    request = active["request_id"]
    require(type(request) is str and re.fullmatch("[a-f0-9]{32}", request)
            and authority["request_id"] == terminal["request_id"] == request
            and authority["schema_version"] == 2
            and authority["single_use"] == box.PILOT and authority["modes"] == ["manual"]
            and terminal["status"] == "incomplete" and terminal["restore_verified"] is False)
    consumed_path = box.PILOT_STATE / "consumed.json"
    if os.path.lexists(consumed_path):
        require(after_incomplete == request)
        consumed = record(consumed_path)
        require(consumed["request_id"] == request and consumed["operation"] == box.PILOT
                and type(consumed["started"]) is int
                and authority["valid_from"] <= consumed["started"] < authority["valid_until"])
    else:
        require(after_incomplete is None)
    history = STATE / "terminal-attempts"
    history.mkdir(mode=0o700, exist_ok=True)
    protected(history, directory=True)
    require(stat.S_IMODE(history.lstat().st_mode) == 0o700)
    require(all(path.lstat().st_dev == history.stat().st_dev for path in paths))
    archive = history / request
    archive.mkdir(mode=0o700)
    sync(history)
    for path in paths:
        path.rename(archive / path.name)
        sync(path.parent)
        sync(archive)


def archive_once(box, revision, operation, after_incomplete=None):
    """An OS administrator already selected by node_exec. No caller supplied path or plan."""
    require(operation in ("--archive-check", "--start-once"))
    base = Path(__file__).parent.parent
    enabled(base)
    require(unit_state() == "inactive" and box.AUTHORIZATION == AUTHORITY)
    claim = STATE / "owner-001-start.json"
    for path in (REVIEW, CANDIDATE, DELEGATION, box.DISPATCH):
        require(not os.path.lexists(path))
    if operation == "--start-once":
        archive_previous(box, claim, after_incomplete)
    require(not any(os.path.lexists(path) for path in (AUTHORITY, claim, box.PILOT_STATE)))
    protected(box.OWNER_PROPOSAL)
    protected(box.POLICY)
    request = os.urandom(16).hex()
    try:
        grant = box.archive_grant(request)
    except Exception as error:
        # Selected fixed names only. Never include paths, data or exception messages.
        phase = "inputs"
        trace = error.__traceback__
        while trace:
            frame = trace.tb_frame
            if frame.f_globals is vars(box):
                phase = {"_archive_policy":"policy", "_archive_selection":"selectors",
                         "_archive_absences":"omissions", "_archive_components":"components",
                         "_archive_window":"deadline", "archive_device_inputs":"media",
                         "_pilot_target":"media"}.get(
                             frame.f_code.co_name, phase)
            trace = trace.tb_next
        raise ReviewError("archive-check-refused-" + phase) from None
    require(grant["request_id"] == request and grant["single_use"] == box.PILOT
            and grant["schema_version"] == 2 and "enabled" not in grant and grant["modes"] == ["manual"]
            and grant["valid_from"] <= time.time() < grant["valid_until"])
    if operation == "--archive-check":
        return "archive-inputs-verified custody=pending activation=false"
    enabled(base)
    require(unit_state() == "inactive")
    box.selected.supervisor.private_directory(STATE)
    raw = box.selected.supervisor.canonical_json(grant)
    # Both durable publications are exclusive. Never replace a previous
    # claim or redispatch after loss of the systemd reply.
    publish(claim, json.dumps({"request_id":request,"revision":revision}).encode(), 0o600)
    publish(AUTHORITY, raw, 0o600)
    enabled(base)
    ctl("--no-block", "start", UNIT)
    return "archive-submitted custody=pending request_id=" + request


def audit_reader_group():
    installer = pwd.getpwnam("arthe")  # Same installer as the publication transaction.
    group = grp.getgrgid(installer.pw_gid)
    members = set(group.gr_mem) | {p.pw_name for p in pwd.getpwall() if p.pw_gid == group.gr_gid}
    require(installer.pw_uid != 0 and group.gr_gid != 0 and members == {installer.pw_name})
    return group.gr_gid


def publish_source_audit(box, proposal, pins, review, native, *, reader_gid):
    selection = proposal["template"]["selection"]
    declared = {s["path"]: r["id"] for r in selection["bindings"] for s in r["selectors"]
                if s["kind"] == "sqlite"}
    rows = []
    for relative in sorted(native):
        path = box.coordinator.assembly.base_capture.path("/" + str(relative))
        family = {}
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                info = Path(str(path) + suffix).lstat()
            except FileNotFoundError:
                require(suffix != "")
                continue
            require(stat.S_ISREG(info.st_mode))
            family[suffix] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        rows.append(dict(path=str(path), resource=declared.get(str(path)), family=family))
    require(set(declared) <= {row["path"] for row in rows})
    request = review["request_id"]
    require(re.fullmatch("[a-f0-9]{32}", request))
    artifact = Path("/run") / ("gway-box-sqlite-audit-" + request + ".json")
    report = dict(id=request, box_revision=BOX, remote_revision=Path(__file__).parent.name,
                  plan_sha256=proposal["plan_sha256"], selection_sha256=pins["selection_sha256"], sqlite=rows)
    data = box.coordinator.supervisor.canonical_json(report)
    publish(artifact, data, 0o640, reader_gid=reader_gid)
    return ("archive-source-verified custody=pending activation=false"
            f" audit={artifact} sha256={hashlib.sha256(data).hexdigest()}"
            f" declared_sqlite={len(declared)} discovered_sqlite={len(rows) - len(declared)}")


def archive_custody_check(box, base, *, source_only=False):
    """Exercise real admission until read-only custody exits."""
    require(unit_state() == "inactive")
    if not source_only or os.path.lexists(box.PILOT_STATE):
        protected(box.PILOT_STATE, directory=True)
    require(not any(os.path.lexists(box.PILOT_STATE / name)
                    for name in ("consumed.json.pending", "terminal.json.pending")))
    reader_gid = audit_reader_group() if source_only else None
    if os.path.lexists(box.PILOT_STATE / "consumed.json"):
        terminal = box._parse(box._read(box.PILOT_STATE / "terminal.json", uid=0, private=True))
        consumed = box._parse(box._read(box.PILOT_STATE / "consumed.json", uid=0, private=True))
        require(terminal["request_id"] == consumed["request_id"]
                and terminal["status"] in ("incomplete", "pending-boot"))
    deadline = time.monotonic() + 540
    phase = "inputs"
    try:
        require(box.systemd.verify_legacy_inactive() is True)
        proposal, raw, policy, enrollment, source = box._archive_inputs()
        pins = box._archive_pins(proposal, raw, enrollment, source)
        authority, power = box._archive_components()
        def guard():
            enabled(base)
            power(80000, box.coordinator.supervisor.remaining(deadline))
            require(box._read(box.POLICY, uid=0, private=True) == raw
                    and box._parse(box._read(box.OWNER_PROPOSAL, uid=0, private=True)) == proposal)
            return True
        phase = "budget"
        budget_root = box.PILOT_STATE if box.PILOT_STATE.exists() else box.PILOT_STATE.parent
        initial = box.coordinator._initial_budget(box._archive_budget(), budget_root,
                                                  deadline=deadline, window_open=guard)
        require(all(initial.get(k) is True for k in (
            "initial_budget_verified", "resource_pressure_clear", "private_staging_storage_verified")))
        phase = "layout"
        review = dict(request_id=os.urandom(16).hex(), policy_sha256=pins["operational_policy_sha256"],
                      selection_sha256=pins["selection_sha256"], enrollment_sha256=pins["erase_enrollment_sha256"],
                      single_reader=True, disposable_target=True, prior_generation_sha256=None,
                      target_reserve_bytes=32*1024**2, target_reserve_inodes=8192)
        bundle, exclusions, settings = box._archive_layout(proposal, policy, enrollment, review)
        phase = "packages"
        with box.coordinator.system.hold_debian_packages() as packages:
            box.coordinator._proof(packages, {}, ("root_package_lock_held",))
            phase = "source"
            require(box.coordinator.assembly.base_capture.verify_source_closure(
                Path("/"), [*exclusions, *settings["codex_homes"]], guard, deadline))
            phase = "source-plan"
            scan, _ = box.coordinator.assembly.base_capture.prepare_archive_source(
                bundle["plan"]["base_capture"], source_root=Path("/"),
                source_firmware=Path("/boot/firmware"), parent=box.PILOT_STATE,
                exclusions=exclusions, guard=guard, deadline=deadline)
            if settings["codex_homes"]:
                usage = scan[-2]
                settings.update(max_bytes=usage["bytes"] + max(2**30, usage["bytes"]//8),
                                max_inodes=usage["entries"] + max(65536, usage["entries"]//8))
                bundle["plan"]["base_capture"] = box.archive_base_spec(
                    proposal, exclusions=exclusions, **settings)
                bundle["custody"]["target_projection"]["root"] = usage
            if source_only:
                phase = "source-audit"
                require(guard() and audit_reader_group() == reader_gid)
                return publish_source_audit(box, proposal, pins, review, scan[0], reader_gid=reader_gid)
            phase = "custody"
            media = authority(bundle, runtime=box.coordinator)
            with media["hold_custody"](deadline, guard) as custody:
                box._pilot_target(custody.device, box.coordinator._observe(deadline))
                custody.recheck()
        require(guard())
    except Exception as error:
        raise ReviewError("archive-custody-" + phase + "-refused " + box.public_reason(error)) from None
    counts = scan[-1]
    return ("archive-custody-verified read_only=true activation=false"
            f" sockets={counts['socket']} fifos={counts['fifo']} runtime_fifos={counts['runtime-fifo']}"
            f" codex_runtime_roots_excluded={len(settings['codex_homes'])}"
            f" codex_links_with_omitted_targets={counts.get('codex-links', 0)}"
            f" selected_sqlite={len(bundle['plan']['base_capture']['native_sqlite'])}"
            f" discovered_sqlite={len(scan[0])} retained_root_bytes={scan[-2]['bytes']}")


def accept(run_id, after_incomplete=None):
    require(run_id in ("--archive-check", "--start-once", "--archive-custody-check", "--archive-source-check"))
    require(sys.flags.isolated and sys.dont_write_bytecode and os.getresuid() == (0, 0, 0)
            and socket.gethostname().split(".")[0] == "gway-001")
    here = Path(__file__)
    protected(here)
    revision = here.parent.name
    require(re.fullmatch("[a-f0-9]{40}", revision)
            and here == Path("/opt/gway-box-owner") / revision / "box-owner.py")
    enabled(here.parent.parent)
    gate = module(here.with_name("deploy-gway-box-timer.py"))
    require(gate.api("repos/" + REMOTE + "/branches/main")["commit"]["sha"] == revision)
    gate.verify_release(BOX, 204)
    with stable_runtime(mutate=run_id == "--start-once"):
        enabled(here.parent.parent)
        runtime(gate)
        box = module(RUNTIME / "scripts/recovery-installed.py")
        if run_id == "--archive-source-check":
            return archive_custody_check(box, here.parent.parent, source_only=True)
        if run_id == "--archive-custody-check":
            return archive_custody_check(box, here.parent.parent)
        if after_incomplete is not None:
            return archive_once(box, revision, run_id, after_incomplete)
        return archive_once(box, revision, run_id)


def main(argv):
    try:
        if len(argv) == 3:
            operation, qualifier, request = argv
            require(operation == "--start-once" and qualifier == "--after-incomplete"
                    and re.fullmatch("[a-f0-9]{32}", request))
            status = accept(operation, request)
        else:
            require(len(argv) == 1)
            status = accept(argv[0])
    except ReviewError as error:
        print(str(error))
        return 1
    except Exception:
        print("owner-operation-not-confirmed")
        return 1
    print(status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
