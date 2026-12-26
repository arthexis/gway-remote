"""Local rehearsal only. Root owns package/admin locks, executor owns Jobs.

The only root entry is direct isolated execution of this reviewed file.
No capture, device, activation, dispatch installation or recovery authority.
"""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager

ROOT = Path("/run/gway-box-rehearsal")
BOX = Path("/opt/gway-box/scripts")
REMOTE = Path("/usr/local/bin/gway-remote")
HEX = re.compile("[0-9a-f]{64}")
LIMIT = 1024 * 1024


def check(ok):
    if not ok:
        raise ValueError("rehearsal unavailable")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique)


def protected(path, *, private=True, limit=LIMIT):
    check(path.is_absolute() and path.resolve(strict=True) == path)
    for parent in path.parents:
        info = parent.lstat()
        check(info.st_uid == 0 and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
              and not info.st_mode & (0o077 if private else 0o022)
              and 0 < info.st_size <= limit)
        data = stream.read(limit + 1)
        after = path.lstat()
        check(len(data) == info.st_size and os.path.samestat(info, after)
              and info.st_ctime_ns == after.st_ctime_ns)
        return data


def load_box(name):
    path = BOX / (name + ".py")
    protected(path, private=False)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def project(box, manifest):
    # An offline copy of the reviewed inputs. Never read or install a grant.
    raw = {}
    for key in ("dispatch", "policy"):
        raw[key] = protected(ROOT / (key + ".json"))
        check(sha(raw[key]) == manifest[key])
    bundle = box.validate_recurring(parse(raw["dispatch"]))
    review = bundle["review"]
    box._component_bytes(bundle)
    requirements = box.capture_requirements(
        bundle, raw["policy"], protected(box.PROVIDER, private=False), review["mode"])
    check(review["box_id"] == os.uname().nodename.split(".")[0]
          and review["box_id"] == manifest["node"] and manifest["boot"] == boot()
          and review["selection_sha256"] == manifest["selection"]
          and review["policy_sha256"] == manifest["policy"]
          and requirements["backup_admitted"] is False)
    for source in manifest.get("effects", []):
        if source.get("method") == "held-writer-v1":
            bindings = box.selected._review(bundle["inventory"], bundle["dependencies"],
                                            bundle["selection"], bundle["approval"], review["approval_sha256"])
            select_writers(source, manifest["writers"], bindings, box.digest)
    return review, requirements


def select_writers(source, writers, bindings, seal):
    rows = {w["operation"]: w for w in writers}
    for entry in source["entries"]:
        outcome = entry["outcome"]
        row = rows[entry["operation"]]
        check(entry["binding"] == digest(row))
        if "atomic_file" in outcome:
            binding = bindings[row["resource"]]
            path = Path(outcome["atomic_file"])
            check(path.is_absolute() and ".." not in path.parts and str(path) == outcome["atomic_file"]
                  and binding["method"] == "stable-tree" and seal(binding) == outcome["binding_sha256"]
                  and any(item["kind"] == "directory" and Path(item["path"]) in path.parents
                          for item in binding["selectors"]))


def inventory(spec):
    # An independent installation inventory, distinct from Box's approved
    # projection. Re-read inside every challenge under the administration lock.
    raw = protected(Path(spec["inventory_path"]))
    check(sha(raw) == spec["inventory_sha256"])
    row = parse(raw)
    keys = {"node", "boot", "uid", "registry", "writers", "system_units", "effects"}
    if "local_publications" in spec:
        keys.add("local_publications")
    check(set(row) == keys
          and all(digest(value) == digest(spec[key]) for key, value in row.items()))
    effects(row)
    return row["writers"]


def appliance_pins(spec):
    # Root inventory pins exact invoker evidence separately from its owner.
    # It can never speak for an independent workspace, manager or lease.
    rows = {w["operation"]: w for w in spec["writers"]}
    pins = {}
    for source in spec["effects"]:
        if source.get("method") != "appliance-publication-v1":
            continue
        check(set(source) == {"method", "operations", "receipt_sha256"}
              and len(source["operations"]) == 1 and HEX.fullmatch(source["receipt_sha256"]))
        op, = source["operations"]
        check(op in ("appliance:agentops", "appliance:lcd_sound") and op not in pins)
        app = op.split(":")[1]
        owner = "publisher:" + app
        check(any(s.get("method") == "owner-release-v1" and s["operations"] == [owner]
                  for s in spec["effects"]))
        caller = rows[op]
        deploy = rows["operator-deployment"]
        check(caller["kind"] == "publish" and caller["resource"] == "@base"
              and caller["lock"] == deploy["lock"] and caller["identity"] == deploy["identity"]
              and caller["identity"] != rows[owner]["identity"])
        pins[op] = source["receipt_sha256"]
    return pins


def ansible_pair(directory, uid, pins):
    """Check the actual single-operation root journal, under the publication fence."""
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

    check(set(pins) == {"intent", "settled", "generation"}
          and all(HEX.fullmatch(pin) for pin in pins.values()))
    with publication_hold(directory, 0) as verify:
        raw = protected(directory / "agentops.json", private=False, limit=8192)
        registration = parse(raw)
        check(registration["source_id"] == "agentops"
              and re.fullmatch("[0-9a-f]{40}", registration["revision"]))
        verify(raw, registration["revision"])
        header = protected(directory / ".agentops-publication-returned")
        row = parse(header)
        check(row["owner"] == uid and row["node"] == os.uname().nodename
              and row["role"] == "ansible" and row["resource"] == "agentops.json"
              and re.fullmatch("[0-9a-f-]{36}", row["boot"])
              and re.fullmatch("[0-9a-f]{64}|absent", row["prior"])
              and canonical(row) == header)
        journal = directory / ".agentops-effects"
        prefix = row["nonce"] + "."
        check(protected(journal / (prefix + "operation")) == header)
        operation = sha(header)
        generation = sha(canonical(["agentops-manifest-v1", operation]))
        check(generation == pins["generation"])
        final = sha(canonical(["agentops.json", operation, sha(raw), "verified-readback"]))
        for kind in ("intent", "settled"):
            data = protected(journal / (prefix + kind))
            check(sha(data) == pins[kind] and data == canonical(dict(
                generation=generation, kind=kind, entries=[[1, "ansible", operation, final]])))
        verify(raw, registration["revision"])


def effects(spec):
    # Existing independent, protected projections. Never create a checkpoint
    # or infer settlement from an empty directory or process list.
    # The executor separately runs scope._plan before freeze and under
    # reservation. It rejects every omitted lock except reviewed reads and
    # independent native SQLite DML. Neither needs a settlement checkpoint.
    check(len({row["operation"] for row in spec["writers"]}) == len(spec["writers"]))
    writers = {row["operation"] for row in spec["writers"] if row["lock"] is not None}
    check(writers)
    seen = set()
    indexed = {}
    pins = appliance_pins(spec)
    for source in spec["effects"]:
        coverage = set(source["operations"])
        check(coverage and len(coverage) == len(source["operations"])
              and not seen.intersection(coverage))
        seen.update(coverage)
        if source.get("method") == "appliance-publication-v1":
            check(coverage <= pins.keys())
            continue
        if source.get("method") == "owner-release-v1":
            keys = {"method", "operations", "external"}
            if coverage.intersection({"publisher:repo", "publisher:agentops"}):
                keys.add("sequence")
                pin = source.get("sequence", {})
                check(set(pin) == {"generation", "identity", "tip", "events"}
                      and HEX.fullmatch(pin["generation"]) and HEX.fullmatch(pin["tip"])
                      and type(pin["events"]) is int and 0 < pin["events"] <= 8192
                      and pin["events"] % 2 == 0 and type(pin["identity"]) is list
                      and len(pin["identity"]) == 2
                      and all(type(n) is int and n >= 0 for n in pin["identity"]))
            if "ansible" in source or ("appliance:agentops" in pins and "publisher:agentops" in coverage):
                check(coverage == {"publisher:agentops"})
                check("ansible" in source)
                ansible_pair(REGISTRY, spec["uid"], source["ansible"])
                keys.add("ansible")
            check(set(source) == keys and len(coverage) == 1
                  and coverage <= {"publisher:repo", "publisher:agentops", "publisher:lcd_sound"})
            continue
        if source.get("method") == "held-writer-v1":
            check(set(source) == {"method", "operations", "entries"}
                  and [entry["operation"] for entry in source["entries"]] == source["operations"])
            for entry in source["entries"]:
                owner = entry["outcome"].get("publisher")
                if owner is not None:
                    check(any(s.get("method") == "owner-release-v1" and s["operations"] == [owner]
                              for s in spec["effects"]))
            # Synchronous evidence cannot settle detached workspace or lease effects.
            continue
        check("method" not in source)
        for operation in coverage:
            indexed[operation] = source
        check(type(source["high_water"]) is int and 0 < source["high_water"] <= 65536
              and HEX.fullmatch(source["generation"]))
        check(source["roles"] and type(source["roles"]) is list
              and all(type(role) is str and role for role in source["roles"]))
        if "publisher:agentops" in coverage:
            check(set(source["roles"]) >= {"direct_install", "ansible", "publication", "activation",
                  "rollback", "build", "prune", "quarantine", "manager", "external_workspace"})
        indexes = []
        for kind in ("intent", "settled"):
            path = Path(source[kind]["path"])
            data = protected(path)
            check(sha(data) == source[kind]["sha256"])
            index = parse(data)
            check(json.dumps(index, sort_keys=True, separators=(",", ":")).encode() == data)
            entries = index["entries"]
            check(set(index) == {"generation", "kind", "entries"}
                  and index["generation"] == source["generation"] and index["kind"] == kind
                  and type(entries) is list and len(entries) == source["high_water"])
            ids = set()
            for seq, row in enumerate(entries, 1):
                check(type(row) is list and len(row) == 4)
                number, role, operation, receipt = row
                check(type(number) is int and number == seq and role in source["roles"]
                      and HEX.fullmatch(operation) and HEX.fullmatch(receipt) and operation not in ids)
                ids.add(operation)
            indexes.append(entries)
        check(indexes[0] == indexes[1])
    check(seen == writers)
    for source in spec["effects"]:
        if source.get("method") == "owner-release-v1":
            op, = source["operations"]
            # A synchronous publisher cannot vouch for queued, detached or
            # privileged direct work. Keep an independently fenced source.
            external = source["external"]
            check(external in indexed and external != op)
            bindings = {row["operation"]: row for row in spec["writers"]}
            check(bindings[external]["resource"] == "@base"
                  and bindings[external]["kind"] in ("publish", "mutate")
                  and bindings[external]["identity"] != bindings[op]["identity"])
            roles = set(indexed[external]["roles"])
            if "ansible" in source:
                # Only this privileged manifest operation. All unrelated
                # caller/manager roles still need their independent evidence.
                roles.add("ansible")
            # A Remote invocation never settles other direct installations.
            check({"direct_install", "ansible", "external_workspace"} <= roles)
            if op == "publisher:lcd_sound":
                check({"renderer", "activation", "rollback", "prune", "manager"} <= roles)
            if op == "publisher:agentops":
                check({"manager", "quarantine", "rollback", "activation",
                       "publication", "build", "prune"} <= roles)
    check(type(spec["system_units"]) is list and len(spec["system_units"]) <= 128)
    for unit in spec["system_units"]:
        check(re.fullmatch(r"[a-zA-Z0-9_.@-]+\.(service|timer|scope)", unit) and unit[0] != "-")
        result = subprocess.run(
            ["/usr/bin/systemctl", "show", "--property=LoadState,ActiveState,Job,ControlGroup",
             "--all", "--", unit], env={"LC_ALL": "C"}, timeout=2, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        check(unique([line.split("=", 1) for line in result.stdout.decode().splitlines()]) ==
              {"LoadState": "loaded", "ActiveState": "inactive", "Job": "0", "ControlGroup": ""})


def send(channel, value):
    data = json.dumps(value, allow_nan=False).encode() + b"\n"
    check(len(data) <= LIMIT)
    channel.write(data)
    channel.flush()


def receive(channel):
    line = channel.readline(LIMIT + 1)
    check(line.endswith(b"\n") and len(line) <= LIMIT)
    return parse(line)


def deadline(*_):
    raise TimeoutError("rehearsal timeout")


def exercise(message, jobs, exchange):
    with held_observation(message, jobs, exchange) as guard:
        guard()


@contextmanager
def held_observation(message, jobs, exchange, *, operator_fd=None):
    """Continuous owner checks. No persisted or transferable admission token."""
    from . import box_capture_scope as scope
    from . import mcp_deployment_broker as broker
    spec, review, plan, end = message
    check(time.monotonic_ns() < end <= time.monotonic_ns() + 25_000_000_000)
    check(spec["uid"] == os.geteuid() and spec["node"] == review["box_id"]
          and spec["boot"] == boot() and spec["policy"] == review["policy_sha256"]
          and spec["selection"] == review["selection_sha256"])

    def observed(rows):
        return tuple(scope.Writer(row["operation"], row["resource"], row["kind"],
                                 Path(row["lock"]) if row["lock"] else None,
                                 tuple(row["identity"]) if row["identity"] else None)
                    for row in rows)

    writers = observed(spec["writers"])
    auth = scope.Authority(spec["node"], spec["uid"], spec["boot"], spec["registry"],
                           spec["policy"], scope.digest(plan), jobs.path, tuple(spec["ledger"]),
                           tuple(spec["broker"]), tuple(spec["publication"]), writers, end)
    scope._plan(auth, review, plan)
    scope._named(jobs.path, auth.ledger_id)
    scope._named(broker.STATE_DIR, auth.broker_id, True)
    scope._named(broker.STATE_DIR / broker.LOCK_NAME, auth.publication_id)
    token = secrets.token_hex(16)

    from .box_release_proof import observe, sequence
    from .box_writer_runtime import sample
    from . import appliance_publication
    pins = spec.get("appliance", {})
    apps = [op.split(":")[1] for op in pins]

    def witness(challenge):
        scope._absent(maintenance.lock.with_name("maintenance.uncertain"))
        info = maintenance.lock.parent.lstat()
        check(info.st_uid == auth.uid and not info.st_mode & 0o077
              and stat.S_IMODE(maintenance.lock.lstat().st_mode) == 0o600)
        samples = observe(auth, spec.get("native", []))
        for op, pin in spec.get("sequences", {}).items():
            writer = next(w for w in writers if w.operation == op)
            check(op in samples)
            tip = sequence(writer.lock.parent, writer.identity, pin)
            samples[op][1] = scope.digest([samples[op][1], tip])
        live = sample(spec.get("runtime", []), spec["writers"], plan, samples, end)
        for app, receipt in appliance(samples).items():
            op = "appliance:" + app
            check(op not in live and scope.digest(receipt) == pins[op])
            live[op] = pins[op]
        nonce, projection, current, rows = exchange([challenge, samples, live])
        check(current == scope.digest(spec))
        return nonce, projection, observed(rows), ()

    maintenance = next(w for w in writers if w.operation == "installation")
    check(maintenance.lock == Path(pwd.getpwuid(auth.uid).pw_dir) / ".local/state/maintenance.lock"
          and maintenance.kind == "publish" and maintenance.resource == "@base")
    check(time.monotonic_ns() < end)
    operator = next((w for w in writers if w.operation == "operator-deployment"), None)
    check(operator is not None and operator.kind == "publish" and operator.resource == "@base"
          and operator.lock == maintenance.lock.parent / "gway-remote/deploy.lock"
          and operator.identity != maintenance.identity)
    if not jobs.try_freeze_idle_for_maintenance(token):
        raise RuntimeError("executor unavailable")
    try:
        signal.setitimer(signal.ITIMER_REAL, max(0.001, (end-time.monotonic_ns())/1e9))
        with ExitStack() as stack:
            appliance = appliance_publication.observe(maintenance.lock.parent.parent.parent,
                                                       apps, spec.get("native", []), stack)
            with scope.reserve(auth, review, plan, jobs=jobs, token=token, witness=witness,
                               operator_fd=operator_fd) as guard:
                yield guard
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        scope._named(jobs.path, auth.ledger_id)
        jobs.thaw_admission(token)
    check(time.monotonic_ns() < end)


def existing_jobs(identity, *args, **kwargs):
    from .node_exec_worker import Jobs

    class ExistingJobs(Jobs):
        @contextmanager
        def connection(self, *, observe=False):
            # No creation, migration, recovery or capacity publication.
            check(not observe)
            self._validate_dir()
            from .box_capture_scope import _named
            _named(self.path, identity)
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=1)
            try:
                _named(self.path, identity)
                db.row_factory = sqlite3.Row
                check(db.execute("SELECT 1 FROM gway_exec_schema_stamp,pragma_schema_version "
                                 "WHERE namespace='node_jobs' AND revision=3 AND cookie=schema_version").fetchone())
                with db:
                    yield db
            finally:
                db.close()

    return ExistingJobs(*args, **kwargs)


def owner():
    from .node_exec_identity import require_account
    with socket.socket(fileno=0) as sock, sock.makefile("rwb") as channel:
        pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        check(uid == 0 and pid == os.getppid() and os.geteuid() != 0)
        message = receive(channel)
        require_account(message[1]["selected_user"])
        signal.signal(signal.SIGALRM, deadline)

        def exchange(challenge):
            send(channel, challenge)
            return receive(channel)

        # A supervisor interrupt closes the socket. Complete owned cleanup
        # before honoring group termination. SIGKILL remains indeterminate.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        exercise(message, existing_jobs(tuple(message[0]["ledger"])), exchange)
        send(channel, "released")
    return 0


def digest(value):
    return sha((json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode())


@contextmanager
def publication_hold(directory, uid):
    """Exclude new AgentOps publication starts and reject unfinished writes."""
    check(directory.resolve(strict=True) == directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        check(info.st_uid == uid and not info.st_mode & 0o022)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

        def verify(raw, revision):
            check(os.path.samestat(info, directory.lstat()) and
                  info.st_ctime_ns == directory.lstat().st_ctime_ns)
            device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
            check(any(row.startswith("lock:") and row.split()[2:] ==
                      ["FLOCK", "ADVISORY", "READ", str(os.getpid()), device, "0", "EOF"]
                      for row in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()))
            with os.scandir(fd) as entries:
                for i, entry in enumerate(entries):
                    check(i < 128 and not entry.name.startswith(
                        (".agentops-publication-pending-", ".agentops-rollback-")))
            receipt = parse(protected(directory / ".agentops-publication-returned"))
            check(receipt["schema"] == 1 and receipt["revision"] == revision
                  and receipt["directory"] == [info.st_dev, info.st_ino]
                  and re.fullmatch("[0-9a-f]{32}", receipt["nonce"])
                  and receipt["manifest_sha256"] == sha(raw)
                  and info.st_ctime_ns == directory.lstat().st_ctime_ns)

        yield verify
    finally:
        os.close(fd)


REGISTRY = Path("/etc/gway-mcp-providers")


def supervise(channel, message, verify):
    with ExitStack() as stack:
        _handshake(channel, message, verify, stack)


def _handshake(channel, message, verify, stack):
    publication = None
    spec, _, plan, end = message
    send(channel, message)
    challenges = set()
    baseline = None
    while True:
        response = receive(channel)
        if response == "released":
            check(len(challenges) >= 3)
            break
        check(len(challenges) < 4096 and time.monotonic_ns() < end)
        challenge, samples, live = response
        expected = [op for source in spec.get("runtime", []) for op in source["operations"]]
        expected.extend(spec.get("appliance", {}))
        check(all(live[op] == pin for op, pin in spec.get("appliance", {}).items()))
        check(type(live) is dict and len(live) == len(expected) and set(live) == set(expected)
              and all(HEX.fullmatch(value) for value in live.values()))
        check(type(samples) is dict and set(samples) == set(spec.get("native", [])))
        if baseline is None:
            baseline = samples, live
        check(baseline == (samples, live))
        for op, (revision, evidence) in samples.items():
            check(op in {"publisher:repo", "publisher:agentops", "publisher:lcd_sound"} and HEX.fullmatch(evidence))
            app = op.split(":")[1]
            if app == "agentops" and publication is None:
                publication = stack.enter_context(publication_hold(REGISTRY, 0))
            raw = protected(REGISTRY / (app + ".json"), private=False, limit=8192)
            if app == "agentops":
                publication(raw, revision)
            registration = parse(raw)
            check(registration["source_id"] == app and registration["revision"] == revision
                  and re.fullmatch("[0-9a-f]{40}", revision))
        check(HEX.fullmatch(challenge) and challenge not in challenges)
        challenges.add(challenge)
        observed = verify()
        check(time.monotonic_ns() < end)
        send(channel, [challenge, digest(plan), digest(spec), observed])
    check(time.monotonic_ns() < end)


@contextmanager
def admin_hold(binding):
    path = Path(binding["path"])
    check(path.is_absolute() and path.resolve(strict=True) == path)
    for parent in path.parents:
        info = parent.lstat()
        check(info.st_uid == 0 and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        check(info.st_uid == 0 and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
              and not info.st_mode & 0o077 and [info.st_dev, info.st_ino] == binding["identity"])
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def verify():
            check(os.path.samestat(info, path.lstat()) and info.st_ctime_ns == path.lstat().st_ctime_ns)
            key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
            check(any(line.startswith("lock:") and line.split()[2:] ==
                      ["FLOCK", "ADVISORY", "WRITE", str(os.getpid()), key, "0", "EOF"]
                      for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()))

        verify()
        yield verify
        verify()
    finally:
        os.close(fd)


@contextmanager
def local_publications(bindings, account):
    # These two existing writers affect the reviewed local-system base.
    # The independent inventory fixes the actual inode and scope.
    # This is a contention and continuity check, not a cleanup receipt.
    expected = {
        "reports": (Path("/var/lib/ocpp-reports/diagnostics"),
                    "ocpp-reports", True),
        "catalog": (Path(account.pw_dir) / ".local/state/arthexis-catalog/refresh.lock",
                    account.pw_name, False),
    }
    check(type(bindings) is dict and set(bindings) <= set(expected))

    def check_enrollment():
        # An existing producer at an unbound canonical path is a conflict.
        # Missing paths cannot cancel a binding in the reviewed inventory.
        for name, (path, _, _) in expected.items():
            if name not in bindings:
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                raise ValueError("local publisher omitted")

    check_enrollment()
    with ExitStack() as stack:
        held = []
        for name in sorted(bindings):
            path, owner, folder = expected[name]
            uid = pwd.getpwnam(owner).pw_uid
            binding = bindings[name]
            check(path.resolve(strict=True) == path and str(path) == binding["path"])
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW |
                         (os.O_DIRECTORY if folder else 0))
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            check(uid > 0 and info.st_uid == uid and not info.st_mode & 0o002
                  and [info.st_dev, info.st_ino] == binding["identity"]
                  and (stat.S_ISDIR(info.st_mode) if folder else
                       stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o020))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append((fd, path, info))

        def verify():
            check_enrollment()
            for fd, path, info in held:
                check(path.resolve(strict=True) == path and os.path.samestat(info, path.lstat())
                      and info.st_ctime_ns == os.fstat(fd).st_ctime_ns)
                device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
                check(any(line.startswith("lock:") and line.split()[2:] ==
                          ["FLOCK", "ADVISORY", "WRITE", str(os.getpid()), device, "0", "EOF"]
                          for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()))
            if "reports" not in bindings:
                return
            public = Path("/var/lib/ocpp-reports/diagnostics-public")
            try:
                public_info = public.lstat()
            except FileNotFoundError:
                return
            check(stat.S_ISDIR(public_info.st_mode) and public.resolve(strict=True) == public)
            with os.scandir(public) as scan:
                for i, item in enumerate(scan):
                    check(i < 4096 and not item.name.startswith(".staged-")
                          and not item.name.endswith(".previous"))

        verify()
        yield verify
        verify()


def run(pin, stage):
    check(os.getresuid() == (0, 0, 0) and sys.flags.isolated and sys.dont_write_bytecode
          and HEX.fullmatch(pin))
    # Refuse imports via the caller's environment or writable module paths.
    check(sys.flags.no_site)
    start = time.monotonic_ns()
    end = start + 24_000_000_000
    signal.signal(signal.SIGALRM, deadline)
    signal.setitimer(signal.ITIMER_REAL, 29)
    stage[0] = "review"
    directory = ROOT.lstat()
    check(directory.st_uid == 0 and stat.S_ISDIR(directory.st_mode)
          and stat.S_IMODE(directory.st_mode) == 0o700)
    path = ROOT / "review.json"
    raw = protected(path)
    check(sha(raw) == pin)
    manifest = parse(raw)
    check(time.monotonic_ns() <= manifest["deadline_ns"] <= start + 300_000_000_000)
    end = min(end, manifest["deadline_ns"])
    check(sha(protected(Path(__file__), private=False)) == manifest["supervisor"])
    check(sha(protected(REMOTE, private=False, limit=64 * LIMIT)) == manifest["remote"])

    def runtime():
        files = manifest["runtime"]
        check(len(files) == 34 and "scripts/recovery-installed.py" in files
              and "scripts/recovery-system-admission.py" in files)
        for relative, expected in files.items():
            check(re.fullmatch(r"scripts/[a-z0-9-]+\.py|docs/recovery/policy-v1\.schema\.json", relative)
                  and sha(protected(BOX.parent / relative, private=False)) == expected)
        check(sha(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()) == manifest["runtime_sha256"])

    stage[0] = "runtime"
    runtime()
    box = load_box("recovery-installed")
    packages = load_box("recovery-system-admission")
    stage[0] = "projection"
    review, plan = project(box, manifest)
    account = pwd.getpwnam(review["selected_user"])
    check(account.pw_uid == manifest["uid"] != 0)
    spec = {k: manifest[k] for k in ("uid", "node", "boot", "selection", "policy", "registry",
                                     "ledger", "broker", "publication", "writers")}
    spec["appliance"] = appliance_pins(manifest)
    spec["runtime"] = [s for s in manifest["effects"] if s.get("method") == "held-writer-v1"]
    spec["native"] = [source["operations"][0] for source in manifest["effects"]
                      if source.get("method") == "owner-release-v1"]
    spec["sequences"] = {s["operations"][0]: s["sequence"] for s in manifest["effects"]
                         if s.get("method") == "owner-release-v1" and "sequence" in s}
    stage[0] = "package-or-admin-lock"
    with (packages.hold_debian_packages() as held, admin_hold(manifest["admin"]) as admin,
          local_publications(manifest["local_publications"], account) as local):
        def verify():
            stage[0] = "continuity"
            held.recheck()
            admin()
            check(protected(path) == raw and project(box, manifest) == (review, plan)
                  and time.monotonic_ns() < manifest["deadline_ns"])
            stage[0] = "writer-inventory-or-effects"
            local()
            rows = inventory(manifest)
            local()
            admin()
            held.recheck()
            stage[0] = "owner-or-release"
            return rows

        verify()
        parent, child = socket.socketpair()
        with parent, child:
            parent.settimeout(24)
            check(time.monotonic_ns() < end)
            check(sha(protected(REMOTE, private=False, limit=64 * LIMIT)) == manifest["remote"])
            proc = subprocess.Popen(
                ["/usr/bin/python3", "-IBS", str(REMOTE), "box-rehearsal-owner"],
                stdin=child, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                user=account.pw_uid, group=account.pw_gid, extra_groups=[], umask=0o077,
                cwd="/", env={"HOME": account.pw_dir, "PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            child.close()
            try:
                with parent.makefile("rwb") as channel:
                    supervise(channel, [spec, review, plan, end], verify)
                check(proc.wait(timeout=2) == 0)
            finally:
                parent.close()
                # Disconnect triggers owner finally. Never kill a thaw in progress.
                if proc.poll() is None:
                    proc.wait(timeout=max(.01, 28 - (time.monotonic_ns()-start)/1e9))
    stage[0] = "runtime-recheck"
    runtime()
    check(time.monotonic_ns() < end)
    print('{"rehearsal":"released","backup_admitted":false}')


if __name__ == "__main__":
    stage = ["arguments"]
    try:
        check(len(sys.argv) == 3 and sys.argv[1] == "--review-sha256")
        run(sys.argv[2], stage)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(rehearsal="unverified", stage=stage[0], backup_admitted=False)))
        sys.exit(1)
