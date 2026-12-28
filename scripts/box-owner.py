"""Local owner acceptance of an exact, completed public GitHub approval.

Only an administrator on 001 runs this from a protected release. No runner
privileges or network listener. All private inputs and outputs remain local.
"""
import contextlib
import datetime
import fcntl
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
WORKFLOW = ".github/workflows/gway-box-owner.yml"
BOX = "1d0cfdc5654a4280668300c53dbdc4a66a98b65b"
UNIT = "gway-box-owner-once.service"
DEST = Path("/etc/systemd/system") / UNIT
RUNTIME = Path("/opt/gway-box")
AUTHORITY = Path("/etc/gway-box/recovery-run-authority.json")
STATE = Path("/var/lib/gway-box-opportunities")
REVIEW = Path("/etc/gway-box/owner-once-review.json")
UNIT_BYTES = "[Unit]\nDescription=Box 001 single authorized manual recovery copy\nConditionHost=gway-001\nConditionPathExists=/etc/gway-box/recovery-run-authority.json\n\n[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\nStateDirectory=gway-box-owner-once\nStateDirectoryMode=0700\nExecStart=/usr/bin/python3 -IB /opt/gway-box/scripts/recovery-installed.py --owner-once\nTimeoutStartSec=infinity\nRestart=no\n".encode("ascii")
# Git blob identities from the independent, CI-verified Box #174 tree.
BLOBS = {
    "scripts/gway-box.py": "e78f3b12f53eded17db1d44615a4dec630e49f8c",
    "scripts/recovery-timer.py": "6bed0324cf7766a5cf995436e24768e4230c46a6",
    "scripts/recovery-opportunity.py": "36e83fd022a67e95bd28913b2676f7a994dc74e0",
    "scripts/recovery-schedule.py": "3ef35a48f2e0fbddd90a6602bb85037d3f16f2b9",
    "scripts/recovery-policy.py": "bd9094053309eb268d4782b69e5341ad8c827df8",
    "scripts/recovery-owner-reservation.py": "a47642efae6375c49a6dee8194948b03dce95773",
    "scripts/shared-maintenance-lock.py": "1c35f3a5ca6391a6c85a4465497af0682857cfce",
    "scripts/recovery-system-admission.py": "f50eb55ea5732a54bf2c720c0f2a6b4b1c4c9dca",
    "scripts/recovery-systemd.py": "b1d7d102a2663a66c85fcf693409d4cda143a9ea",
    "scripts/recovery-quiescence.py": "7580ddcec5993b48a74d308a6e1dfee1c1d74121",
    "scripts/recovery-selected-stage.py": "a46e66c6321bffdfc93e62fd981e69ab1044d08e",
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
    "scripts/recovery-card-writer.py": "bbc07775c33c74b471117844289ed38ba2bd81c7",
    "scripts/recovery-journal.py": "81c0a88432a6ea25bc56655c84c9059573b8ebd2",
    "scripts/recovery-owner-bridge.py": "bd00ba3d4c6d92bbde09c47d797d062b23385859",
    "scripts/recovery-assembly.py": "15a5fa28d7b164902f4f84c3cae8225bdb2def6e",
    "scripts/recovery-coordinator.py": "a23e5e7c73fc5648eb0a556b32798246a86cf558",
    "scripts/recovery-installed.py": "99d5e82707c4c8bfb9288596b5051c661d52c8f6",
    "scripts/recovery-notices.py": "dbe7889c28ace387563e1e67c3585528097a7512",
    "scripts/recovery-audit.py": "0f8e38df426757f1270f7016cacab8a4d6d362a5",
    "scripts/recovery-generation.py": "f128ca9d9cb291bbbe17955805d7764fa34da064",
    "scripts/recovery-base.py": "c5e11d1bce28d16db89a884462196a9b1fb92e30",
    "docs/recovery/policy-v1.schema.json": "f5c09b5cc296b7ad75348db9e82d0cab61f66f08",
    "scripts/recovery-fleet.py": "7016647cb6bd64c09c967e659d4dcedd76fe19f0",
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


def approval(read, run_id, revision, now, *, after=0):
    require(re.fullmatch("[1-9][0-9]{0,18}", run_id))
    base = "repos/" + REMOTE
    require(read(base + "/branches/main")["commit"]["sha"] == revision)
    run = read(base + "/actions/runs/" + run_id)
    require(run["id"] == int(run_id) and run["event"] == "workflow_dispatch"
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == REMOTE
            and run["actor"]["login"] == run["triggering_actor"]["login"] == "arthexis"
            and run["head_branch"] == "main" and run["head_sha"] == revision
            and run["path"] == WORKFLOW and run["run_attempt"] == 1
            and run["status"] == "completed" and run["conclusion"] == "success")
    created = datetime.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
    require(created.tzinfo and after < created.timestamp() and 0 <= now - created.timestamp() <= 900)
    jobs = read(base + "/actions/runs/" + run_id + "/attempts/1/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]) == 1)
    job = jobs["jobs"][0]
    require(job["name"] == "approve" and job["conclusion"] == "success"
            and job["status"] == "completed" and job["head_sha"] == revision)
    return {"Box 001 provision-unit": "provision-unit",
            "Box 001 delegated-once": "delegated-once",
            "Box 001 start-once": "start-once"}[run["display_title"]]


def runtime(gate):
    require(set(gate.FILES) == set(BLOBS) and len(BLOBS) == 37)
    manifest = {}
    for name, expected in BLOBS.items():
        path = RUNTIME / name
        protected(path)
        digest = gate.file_digest(path, installed=True)
        if name in gate.RUNTIME_FILES:
            manifest[name] = digest
        data = path.read_bytes()
        require(hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == expected)

    require(set(manifest) == set(gate.RUNTIME_FILES))
    return manifest


@contextlib.contextmanager
def stable_runtime():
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
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        require(os.path.samestat(info, lock.lstat()))
        yield
    finally:
        os.close(fd)


def publish(path, data, mode):
    protected(path.parent, directory=True)
    pending = path.with_name(path.name + ".owner-pending")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(data)
        stream.flush()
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
    fields = "LoadState,FragmentPath,DropInPaths,NeedDaemonReload,UnitFileState,ActiveState,Job"
    state = dict(line.split("=", 1) for line in
                 ctl("show", "--all", "--property=" + fields, UNIT).stdout.splitlines())
    require(state["LoadState"] == "loaded" and state["FragmentPath"] == str(DEST)
            and state["DropInPaths"] == "" and state["NeedDaemonReload"] == "no"
            and state["UnitFileState"] == "static" and state["Job"] in ("", "0"))
    return state["ActiveState"]


def provision():
    # No overwrite, enable, timer, grant, profile or activation.
    require(not os.path.lexists(DEST) and not os.path.lexists(AUTHORITY))
    require(ctl("show", "--property=LoadState", "--value", UNIT, wait=True).stdout.strip() == "not-found")
    publish(DEST, UNIT_BYTES, 0o644)
    ctl("daemon-reload")
    require(unit_state() == "inactive")
    return "unit-inactive"


def private_review(box, run_id, now):
    review = box._parse(box._read(REVIEW, uid=0, private=True))
    return reviewed_grant(box, run_id, now, review)


def reviewed_grant(box, run_id, now, review, operational_pin=None):
    require(set(review) == {"run_id", "scope", "dispatch_sha256", "selection_sha256",
                            "erase_enrollment_sha256", "valid_until"}
            and review["scope"] == "001-full-system-complete-kindle-archive-only"
            and review["run_id"] == run_id and type(review["valid_until"]) is int
            and now < review["valid_until"] <= now + 86400)
    pin = review["dispatch_sha256"]
    envelope, policy, _ = box._installed_inputs(pin, "manual")
    require(envelope["schema_version"] == 3 and (operational_pin is None or
            hashlib.sha256(policy).hexdigest() == operational_pin))
    template = envelope["template"]
    box._pilot_selection(template, review)
    meta = template["review"]
    require(review["erase_enrollment_sha256"] == meta["enrollment_sha256"]
            and review["valid_until"] - now > meta["estimated_seconds"])
    instant = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    schedule = box.selected.schedule
    local = schedule.window(schedule.policy_module.parse(policy), instant)[0]
    box._gate(dict(template, review=dict(meta, mode="manual", scheduled_date=local.date().isoformat())),
              policy, "manual", instant)
    with box._node_scope(envelope):
        box._pilot_idle()
        observation = box.coordinator._observe(time.monotonic() + 10)
        device = box.coordinator.card.media.match(template["enrollment"], observation)
        box._pilot_target(device, observation)
    # The installed owner checks the policy window again with the fresh
    # request, then obtains all-namespace custody before any device writes.
    return dict(schema_version=1, dispatch_sha256=pin, enabled=True,
                erase_enrollment_sha256=meta["enrollment_sha256"], modes=["manual"],
                valid_from=now, valid_until=review["valid_until"], single_use=box.PILOT,
                selection_sha256=review["selection_sha256"])


def start(box, run_id, *, grant=None):
    require(unit_state() == "inactive" and box.AUTHORIZATION == AUTHORITY
            and not os.path.lexists(AUTHORITY) and not os.path.lexists(box.PILOT_STATE))
    box.selected.supervisor.private_directory(STATE)
    if grant is None:
        grant = private_review(box, run_id, int(time.time()))
    # An interrupted acceptance must never become a second activation.
    publish(STATE / "owner-001-start.json", json.dumps({"run_id": run_id}).encode(), 0o600)
    issued = publish(AUTHORITY, box.selected.supervisor.canonical_json(grant), 0o600)
    result = ctl("start", UNIT, wait=True)
    # On uncertain launch leave the bounded grant for owner reconciliation.
    # Never delete a replacement or revoke an in-flight operation.
    require(unit_state() in ("inactive", "failed"))
    current = AUTHORITY.lstat()
    require(os.path.samestat(issued, current) and current.st_ctime_ns == issued.st_ctime_ns)
    AUTHORITY.unlink()
    sync(AUTHORITY.parent)
    require(result.returncode == 0)
    def receipt(name):
        return box._parse(box._read(box.PILOT_STATE / name, uid=0, private=True))
    spent, terminal = receipt("consumed.json"), receipt("terminal.json")
    require(spent["operation"] == box.PILOT and spent["request_id"] == terminal["request_id"]
            and re.fullmatch("[0-9a-f]{32}", terminal["request_id"])
            and terminal["status"] == "pending-boot" and terminal["restore_verified"] is False)
    return "copy-complete-pending-boot"


def enabled(base):
    try:
        (base / "disabled").lstat()
    except FileNotFoundError:
        return
    raise PermissionError("owner revoked receiver")


CANDIDATE = Path("/etc/gway-box/owner-delegation-candidate.json")
DELEGATION = Path("/etc/gway-box/owner-delegation.json")
SCOPE = "001-full-system-complete-kindle-archive-only"


def delegation(box, path, revision, now):
    """Only local owner configuration can select or narrow this pilot."""
    raw = box._read(path, uid=0, private=True)
    policy = box._parse(raw)
    pins = {"dispatch_sha256", "selection_sha256", "erase_enrollment_sha256",
            "operational_policy_sha256"}
    require(set(policy) == pins | {"scope", "node", "operation", "remote", "box",
                                  "not_before", "expires", "grant_seconds"}
            and policy["scope"] == SCOPE and policy["node"] == "gway-001"
            and policy["operation"] == box.PILOT == "gway-001-full-kindle-archive-sdb-v1"
            and policy["remote"] == revision and policy["box"] == BOX
            and all(re.fullmatch("[0-9a-f]{64}", policy[k]) for k in pins)
            and all(type(policy[k]) is int for k in ("not_before", "expires", "grant_seconds"))
            and policy["not_before"] <= now < policy["expires"] <= policy["not_before"] + 30*86400
            and 0 < policy["grant_seconds"] <= 86400)
    return raw, policy


def enroll(box, revision, now):
    """Authenticated owner configuration phase only. No activation."""
    raw, policy = delegation(box, CANDIDATE, revision, now)
    require(not any(os.path.lexists(p) for p in (AUTHORITY, box.PILOT_STATE,
                STATE / "owner-001-start.json", REVIEW)))
    if os.path.lexists(DELEGATION):
        require(delegation(box, DELEGATION, revision, now)[0] == raw
                and unit_state() == "inactive")
        return "delegation-unchanged"
    envelope, operational, _ = box._installed_inputs(policy["dispatch_sha256"], "manual")
    require(envelope["schema_version"] == 3
            and hashlib.sha256(operational).hexdigest() == policy["operational_policy_sha256"])
    template = envelope["template"]
    box._pilot_selection(template, policy)
    require(template["review"]["enrollment_sha256"] == policy["erase_enrollment_sha256"]
            and template["review"]["estimated_seconds"] < min(policy["grant_seconds"],
                                                              policy["expires"] - now))
    if not os.path.lexists(DEST):
        provision()
    require(unit_state() == "inactive")
    publish(DELEGATION, raw, 0o600)
    return "delegation-installed-inactive"


def delegated(box, gate, revision, run_id):
    raw, policy = delegation(box, DELEGATION, revision, int(time.time()))
    stamp = DELEGATION.lstat()
    def validate():
        enabled(Path(__file__).parent.parent)
        now = int(time.time())
        require(not os.path.lexists(REVIEW)
                and delegation(box, DELEGATION, revision, now)[0] == raw
                and DELEGATION.lstat().st_ctime_ns == stamp.st_ctime_ns
                and approval(gate.api, run_id, revision, now,
                             after=max(policy["not_before"], stamp.st_ctime)) == "delegated-once")
        enabled(Path(__file__).parent.parent)
        require(delegation(box, DELEGATION, revision, int(time.time()))[0] == raw
                and DELEGATION.lstat().st_ctime_ns == stamp.st_ctime_ns)
        return now
    now = validate()
    review = {k: policy[k] for k in ("scope", "dispatch_sha256", "selection_sha256",
                                    "erase_enrollment_sha256")}
    review.update(run_id=run_id, valid_until=min(policy["expires"], now + policy["grant_seconds"]))
    grant = reviewed_grant(box, run_id, now, review, policy["operational_policy_sha256"])
    validate()
    require(int(time.time()) < grant["valid_until"])
    return start(box, run_id, grant=grant)


def latest(read):
    # The owner manager may call this fixed local operation on notification.
    # An ambiguous or newer unrelated dispatch never falls back to an old one.
    rows = read("repos/" + REMOTE + "/actions/workflows/gway-box-owner.yml/runs"
                "?event=workflow_dispatch&branch=main&per_page=1")["workflow_runs"]
    require(len(rows) == 1 and rows[0]["display_title"] == "Box 001 delegated-once"
            and type(rows[0]["id"]) is int)
    return str(rows[0]["id"])


class ReviewError(Exception):
    """Fixed operator guidance only."""


def archived_dispatch(box):
    """Bounded owner-only discovery. Never load a provider or follow a link."""
    directory = box.DISPATCH.parent
    protected(directory, directory=True)
    results = set()
    matches = 0
    for index, path in enumerate(directory.iterdir()):
        require(index < 256)
        if not (path.name in {"dispatch.json", "recurring.draft.json"}
                or re.fullmatch(r"recovery-dispatch[.]json[.][A-Za-z0-9_-]{1,64}", path.name)):
            continue
        matches += 1
        require(matches <= 8)
        raw = box._read(path, uid=0, private=True)
        if path.name == "recurring.draft.json":
            draft = box._parse(raw)
            require(set(draft) == {"site.py", "recovery-dispatch.json"}
                    and draft["site.py"].encode() ==
                    box._read(box.COMPONENTS / "site.py", uid=0, private=False))
            raw = draft["recovery-dispatch.json"].encode()
        require(0 < len(raw) <= box.LIMIT)
        results.add(raw)
    if not results:
        raise ReviewError("Falta el despacho privado v3. Recuperar la copia revisada dispatch.json "
                          "o recurring.draft.json del propietario. El perfil de descubrimiento no la sustituye.")
    if len(results) != 1:
        raise ReviewError("Hay varios despachos privados distintos. El propietario debe conciliar versiones.")
    return results.pop()


def restore_proposal(box, revision, manifest):
    if any(os.path.lexists(p) for p in (box.DISPATCH, AUTHORITY, CANDIDATE, DELEGATION, REVIEW,
            box.PILOT_STATE, STATE / "owner-001-start.json", box.FLEET_ROOT / "profile.json",
            box.DISPATCH.parent / "node-profile.json")):
        raise ReviewError("Hay configuración o actividad previa. Conservarla y revisar con el propietario.")
    raw = archived_dispatch(box)
    try:
        document = box._parse(raw)
        template = box.validate_recurring(document)
        require("fleet" not in template and "manual" in document["modes"])
        require(template["plan"]["generation_evidence"]["runtime_manifest"] == manifest)
        policy = box._read(box.POLICY, uid=0, private=True)
        provider = box._read(box.PROVIDER, uid=0, private=False)
        box._validate(template, policy, provider, template["review"]["mode"])
        box._component_bytes(template)
        pins, count, estimate = summary(box, revision, raw=raw)
        require(pins["operational_policy_sha256"] == hashlib.sha256(policy).hexdigest())
        return raw, count, estimate
    except Exception:
        raise ReviewError("El contrato privado no coincide con el runtime, política o selección. "
                          "Revisar la migración offline del propietario sin modificar los originales.") from None


def recover_local(box, revision, manifest, confirm):
    """Reinstate an exact private dispatch only, never its prior authority."""
    try:
        first = restore_proposal(box, revision, manifest)
        print("001 | despacho v3 privado | sistema y firmware | Kindle solo archivo")
        print("Selectores Kindle", first[1], "| estimación en segundos", first[2])
        print("Solo recuperar configuración. Sin perfil nuevo, autorización ni respaldo.")
        if confirm("Confirme la procedencia del despacho revisado. Escriba RECUPERAR 001: ") != "RECUPERAR 001":
            return "cancelled"
        enabled(Path(__file__).parent.parent)
        box._pilot_idle()
        require(restore_proposal(box, revision, manifest) == first)
        publish(box.DISPATCH, first[0], 0o600)
        return "dispatch-restored-inactive"
    except ReviewError:
        raise
    except Exception:
        raise ReviewError("Revisar permisos, inactividad y publicación local. No sobrescribir archivos.") from None


def summary(box, revision, *, raw=None):
    if raw is None:
        raw = box._read(box.DISPATCH, uid=0, private=True)
    operational = box._read(box.POLICY, uid=0, private=True)
    document = box._parse(raw)
    require(document["schema_version"] == 3 and "manual" in document["modes"])
    template = document["template"]
    review = template["review"]
    selection = template["selection"]
    plan = template["plan"]
    require(plan["base_capture"]["strategy"] == "local-system-v1")
    bindings = {row["id"]: row for row in selection["bindings"]}
    require(set(bindings) == box.PILOT_RESOURCES and len(bindings) == len(selection["bindings"]))
    kindle = bindings["kindle-state"]
    work = [s for s in bindings["worktrees"]["selectors"]
            if s["kind"] == "git-worktree" and Path(s["path"]).name == "kindle-postbox"]
    require(len(work) == 1 and kindle["kindle_disposition"] == "archive-only-v1")
    source = Path(work[0]["path"])
    require({s["id"] for s in kindle["selectors"]} ==
            {row["source"] for row in plan["mappings"] if row["resource"] == "kindle-state"})
    require(source.is_absolute() and ".." not in source.parts)
    pair = box.selected.selection_module.kindle_delegation(bindings, source)
    require(tuple(pair) == ("state", "devices"))
    overlays = box.coordinator.assembly.kindle_overlays(plan["mappings"])
    require(all(overlays.get((source / name).relative_to("/")) == work[0]["id"] for name in pair))
    pins = dict(dispatch_sha256=hashlib.sha256(raw).hexdigest(),
                operational_policy_sha256=hashlib.sha256(operational).hexdigest(),
                selection_sha256=box.digest(selection),
                erase_enrollment_sha256=review["enrollment_sha256"])
    require(pins["selection_sha256"] == review["selection_sha256"]
            == template["approval"]["selection_sha256"]
            and pins["operational_policy_sha256"] == review["policy_sha256"]
            and all(re.fullmatch("[a-f0-9]{64}", value) for value in pins.values()))
    box._pilot_selection(template, pins)
    estimate = review["estimated_seconds"]
    require(type(estimate) is int and 0 < estimate < 86400)
    return dict(pins, node="gway-001", scope=SCOPE, remote=revision, box=BOX,
                operation=box.PILOT, grant_seconds=86400), len(kindle["selectors"]), estimate


def prepare(box, revision, confirm):
    # Before consent only read private configuration. No probing, grant or unit.
    try:
        policy, count, estimate = summary(box, revision)
    except Exception:
        raise ReviewError("Revisar despacho manual v3, política, selección completa y rutas Kindle state/devices.") from None
    print("001 | sistema y firmware | Kindle solo archivo, sin importación | selectores Kindle", count)
    print("Origen /dev/mmcblk0 | destino previsto USB /dev/sdb 125069950976 bytes | excluir /dev/sda")
    print("Estimación en segundos", estimate, "| máximo 24 h | un intento | sin iniciar copia")
    if confirm("Confirme selección completa de Kindle, tarjeta y ventana sin cambios pendientes. Escriba ALTA 001: ") != "ALTA 001":
        return "cancelled"
    try:
        enabled(Path(__file__).parent.parent)
        require(not any(os.path.lexists(p) for p in (AUTHORITY, REVIEW, box.PILOT_STATE,
                                                     STATE / "owner-001-start.json")))
        require(summary(box, revision) == (policy, count, estimate))
        envelope, operational, _ = box._installed_inputs(policy["dispatch_sha256"], "manual")
        require(hashlib.sha256(operational).hexdigest() == policy["operational_policy_sha256"])
        template = envelope["template"]
        box._pilot_selection(template, policy)
    except Exception:
        raise ReviewError("Revisar perfil, versiones, operación previa y autorización privada. No sobrescribir.") from None
    try:
        with box._node_scope(envelope):
            box._pilot_idle()
            observation = box.coordinator._observe(time.monotonic() + 10)
            device = box.coordinator.card.media.match(template["enrollment"], observation)
            box._pilot_target(device, observation)
            rows = box.coordinator.card.media.flatten(observation)
            target = [row for row, disk, _ in rows if disk == "/dev/sdb"]
            require(len(target) == 3 and all(not any(row["mountpoints"]) for row in target))
    except Exception:
        raise ReviewError("Comprobar inactividad, origen, USB autorizado desmontado y disco excluido.") from None
    try:
        now = int(time.time())
        enabled(Path(__file__).parent.parent)
        if os.path.lexists(CANDIDATE):
            _, existing = delegation(box, CANDIDATE, revision, now)
            require(existing == dict(policy, not_before=existing["not_before"], expires=existing["expires"])
                    and existing["expires"] - existing["not_before"] <= 86400)
        else:
            require(not os.path.lexists(DELEGATION))
            candidate = dict(policy, not_before=now, expires=now + 86400)
            publish(CANDIDATE, box.selected.supervisor.canonical_json(candidate), 0o600)
        return enroll(box, revision, now)
    except Exception:
        raise ReviewError("Inspeccionar candidato, caducidad, unidad y política local. No reemplazar ni reactivar.") from None


def local_confirmation(prompt):
    import select
    require(sys.stdin.isatty() and sys.stdout.isatty())
    print(prompt, end="", flush=True)
    if not select.select([sys.stdin], [], [], 120)[0]:
        return ""
    return sys.stdin.readline(32).rstrip("\n")


def accept(run_id):
    require(sys.flags.isolated and sys.dont_write_bytecode and os.getresuid() == (0, 0, 0)
            and socket.gethostname().split(".")[0] == "gway-001")
    here = Path(__file__)
    protected(here)
    revision = here.parent.name
    require(re.fullmatch("[a-f0-9]{40}", revision)
            and here == Path("/opt/gway-box-owner") / revision / "box-owner.py")
    enabled(here.parent.parent)
    gate = module(here.with_name("deploy-gway-box-timer.py"))
    manager = run_id == "--accept-approved"
    preparing = run_id == "--prepare-local"
    recovering = run_id == "--recover-local"
    enrolling = preparing or recovering or run_id == "--enroll-local"
    if manager:
        run_id = latest(gate.api)
    if enrolling:
        require(gate.api("repos/" + REMOTE + "/branches/main")["commit"]["sha"] == revision)
    else:
        operation = approval(gate.api, run_id, revision, time.time())
        require(manager == (operation == "delegated-once"))
    gate.verify_release(BOX, 174)
    with stable_runtime():
        enabled(here.parent.parent)
        manifest = runtime(gate)
        if recovering:
            return recover_local(module(RUNTIME / "scripts/recovery-installed.py"), revision,
                                 manifest, local_confirmation)
        if preparing:
            return prepare(module(RUNTIME / "scripts/recovery-installed.py"), revision, local_confirmation)
        if enrolling:
            return enroll(module(RUNTIME / "scripts/recovery-installed.py"), revision, int(time.time()))
        if manager:
            return delegated(module(RUNTIME / "scripts/recovery-installed.py"), gate, revision, run_id)
        require(approval(gate.api, run_id, revision, time.time()) == operation)
        if operation == "provision-unit":
            return provision()
        return start(module(RUNTIME / "scripts/recovery-installed.py"), run_id)


def main(argv):
    try:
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
