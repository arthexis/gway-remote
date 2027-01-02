"""Linux-only Arthexis content evidence v1. No dispatch or repair authority."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat

APP = "arthexis"
BRIDGE = "scripts/drive-provider-bridge.py"
FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC
SCHEMA = "arthexis-installed-content/v1"


def require(value):
    if not value:
        raise ValueError("unverified evidence")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def parse(data):
    result = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    require(type(result) is dict)
    canonical(result)
    return result


def stamp(value):
    require(type(value) is str)
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                         r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value))
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(instant.tzinfo is not None)
    return instant


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_nlink, info.st_mtime_ns, info.st_ctime_ns)


def mount(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        return next(int(line.split()[1]) for line in stream if line.startswith("mnt_id:"))


@contextmanager
def opened(parent, name, uid, *, directory=False, private=False):
    require(name not in ("", "..") and "/" not in name)
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    require(info.st_uid == uid and not info.st_mode & (0o077 if private else 0o022))
    if directory:
        require(stat.S_ISDIR(info.st_mode))
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    fd = os.open(name, FLAGS | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
    try:
        require(identity(info) == identity(os.fstat(fd)) and mount(fd) == mount(parent))
        yield fd
        require(identity(info) == identity(os.fstat(fd)) ==
                identity(os.stat(name, dir_fd=parent, follow_symlinks=False)))
    finally:
        os.close(fd)


def read(parent, name, uid, *, private=True, limit=65536):
    with opened(parent, name, uid, private=private) as fd:
        size = os.fstat(fd).st_size
        require(0 < size <= limit)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(size + 1)
        require(len(data) == size)
        return data


def measure(source, uid):
    """Hash the full regular-file profile, without following any links."""
    digest = hashlib.sha256(SCHEMA.encode() + b"\0")
    count = total = 0
    bridge = runtime = interpreter = False

    def visit(fd, path, depth):
        nonlocal count, total, bridge, runtime, interpreter
        count += 1
        require(depth <= 64 and count <= 250000)
        info = os.fstat(fd)
        mode = info.st_mode
        require(not mode & 0o6000)
        path.encode("utf-8", "strict")
        attrs = [[os.fsencode(key).hex(), sha(os.getxattr(fd, key))]
                 for key in sorted(os.listxattr(fd), key=os.fsencode)]
        record = [path, mode, info.st_uid, info.st_gid, attrs]
        if stat.S_ISDIR(mode):
            digest.update(canonical(record) + b"\n")
            for name in sorted(os.listdir(fd), key=os.fsencode):
                child = os.stat(name, dir_fd=fd, follow_symlinks=False)
                with opened(fd, name, uid, directory=stat.S_ISDIR(child.st_mode)) as sub:
                    visit(sub, path + "/" + name if path else name, depth + 1)
        else:
            total += info.st_size
            require(total <= 8 * 1024**3)
            file_hash = hashlib.sha256()
            remaining = info.st_size
            while remaining:
                block = os.read(fd, min(remaining, 1024**2))
                require(block)
                file_hash.update(block)
                remaining -= len(block)
            require(not os.read(fd, 1))
            digest.update(canonical(record + [info.st_size, file_hash.hexdigest()]) + b"\n")
            if path in (BRIDGE, "scripts/publications-provider-bridge.py"):
                bridge = bool(mode & 0o111 and info.st_size)
            if path == ".venv/bin/python":
                interpreter = bool(mode & 0o111 and info.st_size)
            if path.startswith(".venv/lib/") and "/site-packages/" in path and info.st_size:
                runtime = True

    with opened(source, ".", uid, directory=True) as root:
        visit(root, "", 0)
    require(bridge and runtime and interpreter)
    return digest.hexdigest()


@dataclass(frozen=True)
class Binding:
    node: str
    revision: str
    recipe_revision: str
    request_id: str
    declaration_sha256: str

    def fields(self):
        require(re.fullmatch(r"[a-f0-9]{32}", self.request_id)
                and re.fullmatch(r"[a-f0-9]{40}", self.revision)
                and re.fullmatch(r"[a-f0-9]{40}", self.recipe_revision)
                and re.fullmatch(r"[a-f0-9]{64}", self.declaration_sha256)
                and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", self.node))
        return dict(schema=SCHEMA, application=APP, **vars(self))


def publish(store, name, record):
    """Exclusive publication. Leftover staging files block automatic retry."""
    temp = name + ".pending"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o400, dir_fd=store)
    with os.fdopen(fd, "wb") as out:
        out.write(canonical(record))
        out.flush()
        os.fsync(fd)
    os.fsync(store)
    os.link(temp, name, src_dir_fd=store, dst_dir_fd=store, follow_symlinks=False)
    os.fsync(store)
    os.unlink(temp, dir_fd=store)
    os.fsync(store)


def bound(row, pin):
    require(all(row[k] == v for k, v in pin.fields().items()
                if k in {"application", "revision", "request_id", "declaration_sha256"}))


def terminal(row):
    fields = {"application", "request_id", "revision", "declaration_sha256",
              "state", "phase", "cleanup_verified", "health", "installed_revision",
              "exit_code", "mutated", "started_at", "worker_at", "activation_at",
              "verification_at", "observed_at", "outcome_at", "finished_at"}
    require(set(row) in (fields, fields | {"launcher_uid"}))
    # The optional observation is included in the existing receipt digest.
    # Keep the old exact schema valid, but reject every other unknown field.
    if "launcher_uid" in row:
        require(type(row["launcher_uid"]) is int and 0 <= row["launcher_uid"] < 2**32 - 1)
    require(row["mutated"] is None or type(row["mutated"]) is bool)
    require(row["phase"] == "terminal" and row["state"] == "succeeded"
            and row["cleanup_verified"] is True and row["health"] is True
            and type(row["exit_code"]) is int and row["exit_code"] == 0
            and row["installed_revision"] == row["revision"]
            and "revocation" not in row and "reason" not in row)
    times = [stamp(row[k]) for k in ("started_at", "worker_at", "activation_at",
                                     "verification_at", "observed_at", "outcome_at", "finished_at")]
    require(times == sorted(times) and times[-1] <= datetime.now(timezone.utc))


def verify_owners(probes):
    """An independent description must conflict, the retained description must own."""
    for probe, held in probes:
        require(os.path.samestat(os.fstat(probe), os.fstat(held)))
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            raise ValueError("owner lock was not held")


@dataclass(frozen=True)
class Evidence:
    """Trusted parent directory descriptors supplied by the local activation owner."""
    releases: int
    broker: int
    locks: int
    store: int
    operator_uid: int
    pin: Binding
    owner_uid: int = 0
    retained: tuple = ()

    def validate(self):
        self.pin.fields()
        require(len({(os.fstat(fd).st_dev, os.fstat(fd).st_ino)
                     for fd in (self.store, self.releases, self.broker, self.locks)}) == 4)
        for fd, uid, mask in ((self.store, self.owner_uid, 0o077),
                              (self.releases, self.owner_uid, 0o022),
                              (self.broker, self.operator_uid, 0o077),
                              (self.locks, self.operator_uid, 0o022)):
            info = os.fstat(fd)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & mask)

    def request(self):
        return read(self.broker, "request-" + self.pin.request_id + ".json", self.operator_uid)

    def content(self, fresh_since=None):
        with opened(self.releases, self.pin.revision, self.owner_uid, directory=True) as release:
            marker = read(release, ".complete", self.owner_uid, private=False)
            require(marker == (self.pin.revision + "\n").encode())
            if fresh_since is not None:
                info = os.stat(".complete", dir_fd=release, follow_symlinks=False)
                require(fresh_since.timestamp() <= info.st_ctime <= datetime.now(timezone.utc).timestamp())
            with opened(release, "source", self.owner_uid, directory=True) as source:
                return measure(source, self.owner_uid)

    def _activation(self):
        self.validate()
        running = self.request()
        row = parse(running)
        bound(row, self.pin)
        require(row["state"] == "running" and row["phase"] == "preflight")
        path = "pending-cleanup-arthexis.json"
        raw = read(self.broker, path, self.operator_uid)
        pending = parse(raw)
        bound(pending, self.pin)
        require(pending["phase"] == "activating" and pending["state"] == "running"
                and "outcome" not in pending and row["started_at"] == pending["started_at"]
                and row["worker_at"] == pending["worker_at"])
        activation = stamp(pending["activation_at"])
        require(stamp(row["started_at"]) <= stamp(row["worker_at"]) <= activation)
        require(activation <= datetime.now(timezone.utc))
        return dict(self.pin.fields(), started_at=row["started_at"], worker_at=row["worker_at"],
                    activation_at=pending["activation_at"], running_sha256=sha(running),
                    pending_sha256=sha(raw))

    def begin_new(self):
        """Called under the installer's locks before creating a new release."""
        initial = self._activation()
        rid = self.pin.request_id
        require(not any(x.startswith(rid + ".") for x in os.listdir(self.store)))
        try:
            os.stat(self.pin.revision, dir_fd=self.releases, follow_symlinks=False)
        except FileNotFoundError:
            publish(self.store, rid + ".intent", initial)
            return
        raise ValueError("existing release cannot be enrolled")

    def capture_new(self):
        """After final writes and before leaving the same activating request."""
        initial = self._activation()
        rid = self.pin.request_id
        intent = read(self.store, rid + ".intent", self.owner_uid)
        require(canonical(initial) == intent)
        digest = self.content(fresh_since=stamp(initial["activation_at"]))
        require(self._activation() == initial)
        publish(self.store, rid + ".candidate", dict(self.pin.fields(), content_sha256=digest,
                intent_sha256=sha(intent), started_at=initial["started_at"], worker_at=initial["worker_at"],
                activation_at=initial["activation_at"], measured_at=datetime.now(timezone.utc).isoformat()))

    @contextmanager
    def snapshot(self):
        self.validate()
        with ExitStack() as stack:
            def lock(fd):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def existing(parent, name):
                lock(stack.enter_context(opened(parent, name, self.operator_uid, private=True)))

            names = ("arthexis-main-reconcile.lock", "ocpp-abb-1-deploy.lock")
            probes = []
            if self.retained:
                require(len(self.retained) == 2)
                for name, held in zip(names, self.retained, strict=True):
                    probe = stack.enter_context(opened(self.locks, name, self.operator_uid, private=True))
                    probes.append((probe, held))
                verify_owners(probes)
            else:
                for name in names:
                    existing(self.locks, name)
            state = stack.enter_context(opened(self.broker, ".", self.operator_uid,
                                                directory=True, private=True))
            lock(state)
            existing(state, ".managed-provider.lock")
            listing = sorted(os.listdir(state))
            require(len(listing) <= 10000)
            for name in listing:
                require(not name.startswith(("pending-cleanup", ".deploy-")))
                if name.startswith(".request-lock-"):
                    existing(state, name)
            yield state, listing
            verify_owners(probes)
            require(sorted(os.listdir(state)) == listing)
            self.validate()

    def receipts(self, state, listing):
        records = {}
        archives = {name for name in listing if name.startswith("archive-")}
        matches = []
        for name in listing:
            if not name.startswith(("request-", "status-", "archive-")):
                continue
            raw = read(state, name, self.operator_uid, limit=100000)
            records[name] = (sha(raw), identity(os.stat(name, dir_fd=state, follow_symlinks=False)))
            if name.startswith("archive-"):
                continue
            row = parse(raw)
            rid = row["request_id"]
            require(re.fullmatch("[0-9a-f]{32}", rid)
                    and re.fullmatch("[a-zA-Z0-9_-]{1,96}", row["application"])
                    and re.fullmatch("[0-9a-f]{40}", row["revision"])
                    and re.fullmatch("[0-9a-f]{64}", row["declaration_sha256"]))
            if name.startswith("status-"):
                require(name == "status-" + row["application"] + ".json")
                require(self._same_request(state, rid, raw))
            else:
                require(name == "request-" + rid + ".json")
            if "archive_sha256" in row:
                # A historical archive cannot substitute for the current request.
                require(rid != self.pin.request_id and name.startswith("request-"))
                archive = "archive-" + rid + ".json"
                require(archive in archives)
                archives.remove(archive)
                audit = parse(read(state, archive, self.operator_uid, limit=100000))
                require(set(audit) == {"digest", "consent_sha256", "original"}
                        and re.fullmatch("[0-9a-f]{64}", audit["consent_sha256"]))
                original = base64.b64decode(audit["original"], validate=True)
                require(sha(original) == row["archive_sha256"] == audit["digest"])
                full = parse(original)
                keys = {"request_id", "application", "revision", "declaration_sha256",
                        "state", "phase", "cleanup_verified", "exit_code", "finished_at"}
                require(canonical(row) == canonical(dict(
                    {k: full[k] for k in keys}, archive_sha256=sha(original))))
                row = full
            # Only the complete successful terminal schema is supported in v1.
            terminal(row)
            if row["application"] == APP and row["revision"] == self.pin.revision:
                if name.startswith("request-"):
                    matches.append(rid)
        require(not archives and matches == [self.pin.request_id])
        raw = self.request()
        require(records["status-arthexis.json"][0] == records["request-" + self.pin.request_id + ".json"][0]
                == sha(raw))
        row = parse(raw)
        bound(row, self.pin)
        terminal(row)
        return records, row, sha(raw)

    def _same_request(self, state, rid, raw):
        return read(state, "request-" + rid + ".json", self.operator_uid) == raw

    def _inspect(self, state, listing, *, witness=None, preparing=False):
        rid = self.pin.request_id
        before, row, receipt = self.receipts(state, listing)
        candidate = read(self.store, rid + ".candidate", self.owner_uid)
        record = parse(candidate)
        intent = read(self.store, rid + ".intent", self.owner_uid)
        original = parse(intent)
        for key in ("running_sha256", "pending_sha256"):
            require(re.fullmatch("[a-f0-9]{64}", original[key]))
        require(canonical(dict(self.pin.fields(), running_sha256=original["running_sha256"],
                pending_sha256=original["pending_sha256"], started_at=row["started_at"],
                worker_at=row["worker_at"], activation_at=row["activation_at"])) == intent)
        expected = dict(self.pin.fields(), content_sha256=record["content_sha256"], intent_sha256=sha(intent),
                        measured_at=record["measured_at"], started_at=row["started_at"],
                        worker_at=row["worker_at"], activation_at=row["activation_at"])
        require(canonical(expected) == candidate
                and re.fullmatch("[a-f0-9]{64}", record["content_sha256"])
                and stamp(row["activation_at"]) <= stamp(record["measured_at"])
                <= stamp(row["verification_at"]))
        seal = dict(expected, candidate_sha256=sha(candidate), receipt_sha256=receipt)
        name = rid + ".seal"
        with opened(self.store, ".", self.owner_uid, directory=True, private=True) as directory:
            entries = {x for x in os.listdir(directory) if x.startswith(rid + ".")}
            required = {rid + ".intent", rid + ".candidate"}
            if preparing:
                require(entries == required)
            else:
                require(entries == required | {name, rid + ".commit"})
                require(type(witness) is bytes and len(witness) == 32)
                commit = canonical(self._commit(seal, witness))
                require(read(directory, name, self.owner_uid) == canonical(seal)
                        and read(directory, rid + ".commit", self.owner_uid) == commit)
            actual = self.content()
            require(actual == self.content())
            require(before == self.receipts(state, listing)[0]
                    and read(directory, rid + ".candidate", self.owner_uid) == candidate
                    and read(directory, rid + ".intent", self.owner_uid) == intent)
            if not preparing:
                require(read(directory, name, self.owner_uid) == canonical(seal)
                        and read(directory, rid + ".commit", self.owner_uid) == commit)
        return actual == record["content_sha256"], seal, before

    def _commit(self, seal, witness):
        return dict(self.pin.fields(), seal_sha256=sha(canonical(seal)),
                    witness_sha256=sha(witness))

    def finalize(self):
        """Return a private witness only after successful publication and lock exit."""
        rid = self.pin.request_id
        with self.snapshot() as (state, listing):
            initial = identity(os.fstat(state))
            matched, seal, records = self._inspect(state, listing, preparing=True)
            require(matched)

            def stable():
                require(identity(os.fstat(state)) == initial and sorted(os.listdir(state)) == listing)
                require(self.receipts(state, listing)[0] == records)

            stable()
            publish(self.store, rid + ".seal", seal)
            stable()
            require(read(self.store, rid + ".seal", self.owner_uid) == canonical(seal))
            witness = secrets.token_bytes(32)
            publish(self.store, rid + ".commit", self._commit(seal, witness))
            stable()
            require(self._inspect(state, listing, witness=witness) == (True, seal, records))
            stable()
        return witness

    def observe(self, witness=None):
        """Point-in-time evidence only. Never confer permission to act."""
        try:
            with self.snapshot() as (state, listing):
                matched, _, _ = self._inspect(state, listing, witness=witness)
            return "match" if matched else "mismatch"
        except (OSError, ValueError, KeyError, TypeError, OverflowError,
                RecursionError, StopIteration, AttributeError):
            return "unknown"


@contextmanager
def installed(pin):
    """Fixed local reader. No caller-selected roots, provisioning or elevation."""
    import pwd

    require(os.geteuid() == 0 and os.uname().nodename == pin.node == "ocpp-abb-1")
    operator = pwd.getpwnam("ubuntu")
    require(operator.pw_uid > 0 and operator.pw_dir == "/home/ubuntu")
    with ExitStack() as stack:
        root = os.open("/", FLAGS | os.O_DIRECTORY)
        stack.callback(os.close, root)

        def directory(path, users):
            fd = root
            for name, uid in zip(path.split("/"), users, strict=True):
                fd = stack.enter_context(opened(fd, name, uid, directory=True))
            return fd

        uid = operator.pw_uid
        yield Evidence(directory("opt/arthexis/releases", (0, 0, 0)),
                       directory("var/lib/gway-mcp-deploy", (0, 0, uid)),
                       directory("home/ubuntu/.local/state", (0, uid, uid, uid)),
                       directory("var/lib/arthexis-content-v1", (0, 0, 0)), uid, pin)


def supervisor_witness(fd=3):
    """Only an immutable, exactly sized memfd handed off by the trusted supervisor."""
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 0 and info.st_size == 32)
    # Linux UAPI linux/fcntl.h, also on Python builds missing these constants.
    seals = 0x000F  # SEAL | SHRINK | GROW | WRITE
    require(fcntl.fcntl(fd, getattr(fcntl, "F_GET_SEALS", 1034)) & seals == seals)
    data = os.pread(fd, 33, 0)
    require(len(data) == 32)
    return data


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=["observe"])
    for key in ("revision", "recipe-revision", "request-id", "declaration-sha256"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args(argv)
    pin = Binding("ocpp-abb-1", args.revision, args.recipe_revision,
                  args.request_id, args.declaration_sha256)
    try:
        with installed(pin) as evidence:
            status = evidence.observe(supervisor_witness())
    except (OSError, ValueError, KeyError, StopIteration):
        status = "unknown"
    print(canonical(dict(schema=SCHEMA, result=status)).decode())
    return {"match": 0, "mismatch": 1, "unknown": 3}[status]


if __name__ == "__main__":
    raise SystemExit(main())
