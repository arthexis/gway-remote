#!/bin/bash
set -euo pipefail
[[ $(hostname -s) == ocpp-abb-1 && $(id -un) == ubuntu ]] || exit 2
    # Read only deployment pins and bounded store metadata, never application rows.
    sudo -n /usr/bin/python3 -I -B - <<'METADATA'
import json, os, pathlib, pwd, re, stat
pins = json.loads(pathlib.Path("/etc/gway-remote/abb-deployments.json").read_bytes())["applications"]
for name in ("arthexis", "ocpp_reports"):
    if not re.fullmatch("[a-f0-9]{40}", pins[name]):
        raise ValueError("invalid application pin")
    print("ABB_PIN", name, pins[name])
db = pathlib.Path("/var/lib/arthexis/db.sqlite3")
info = db.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid != pwd.getpwnam("arthexis").pw_uid:
    raise ValueError("unexpected store identity")
with db.open("rb") as stream:
    header = stream.read(20)
print("ABB_STORE", "bytes", info.st_size, "private", not bool(info.st_mode & 0o077),
      "standalone_header", header[18:] == bytes((1, 1)),
      "sidecars", any(os.path.lexists(str(db)+s) for s in ("-wal", "-shm", "-journal")),
      "reserved", os.path.lexists("/var/lib/arthexis-backups/transition-v4"))
METADATA
# Fixed state and identity checks only. Never print a manifest or service logs.
sudo -n /usr/bin/python3 -I -B - <<'STATUS'
import hashlib, json, os, pathlib, pwd, re, sqlite3, stat, subprocess
from pathlib import Path

def read_diagnostic(path, *, owner=0):
    # The application records only fixed, non-secret reason codes. Refuse
    # redirected, oversized or non-private receipts; never print raw content.
    codes = {"writer_units_active", "service_account_process_present",
             "cgroup_v2_unavailable", "writer_observation_changed",
             "writer_observation_unavailable", "writer_cgroup_populated",
             "store_sidecar_present", "store_file_identity",
             "store_owner_or_mode", "store_size_unsupported",
             "store_space_insufficient", "store_journal_mode",
             "store_header_format", "activation_failed",
             "preparation_process_failed", "preparation_process_unavailable",
             "preparation_evidence_invalid", "candidate_validation_failed",
             "before_image_drift", "candidate_install_failed",
             "writer_reservation_unavailable", "foreign_store_handle",
             "holder_observation_unavailable", "store_identity", "store_sidecars",
             "store_format", "reservation_lost", "snapshot_identity", "snapshot_space",
             "snapshot_write", "snapshot_mismatch", "candidate_identity", "candidate_mismatch"}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return "unavailable"
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
            return "unavailable"
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            return "unavailable"
        record = json.loads(raw)
        if (not isinstance(record, dict) or set(record) != {"schema", "revision", "reason"}
                or record["schema"] != 1 or not isinstance(record["revision"], str)
                or not re.fullmatch("[a-f0-9]{40}", record["revision"])
                or not isinstance(record["reason"], str) or record["reason"] not in codes):
            return "unavailable"
        return record["revision"], record["reason"]
    except (OSError, ValueError, UnicodeError):
        return "unavailable"
    finally:
        os.close(fd)

def transition_milestones(root, *, root_uid, app_uid, attempt_name="transition-v4"):
    """Inspect fixed private custody metadata only; never open database files."""
    def private(path, owner, directory=False):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if (not expected(info.st_mode) or info.st_uid != owner
                or info.st_mode & 0o077 or (not directory and info.st_nlink != 1)):
            raise ValueError("unsafe custody metadata")
        return True

    milestones = {}
    def observe(name, parent, path, owner, directory=False):
        milestones[name] = parent and private(path, owner, directory)
        return milestones[name]

    try:
        if not private(root, root_uid, True):
            return {"state": "unavailable"}
        if not re.fullmatch(r"transition-v4(?:-retry-[a-f0-9]{40})?", attempt_name):
            return {"state": "unavailable"}
        attempt = root / attempt_name
        reserved = observe("reserved", True, attempt, root_uid, True)
        observe("before_image", reserved, attempt / "before.sqlite", app_uid)
        custody = attempt / "custody"
        has_custody = observe("custody", reserved, custody, app_uid, True)
        work = custody / "pre-4.0"
        started = observe("started", has_custody, work, app_uid, True)
        observe("before_hash", started, work / "before.sha256", app_uid)
        observe("baseline", started, work / "baseline.sqlite", app_uid)
        verified = work / "verified"
        importing = observe("import_started", started, verified, app_uid, True)
        for key, name in (("archive", "archive.sqlite"), ("inventory", "manifest.json"),
                          ("report", "private-report.json"), ("checksums", "SHA256SUMS"),
                          ("candidate", "candidate.sqlite")):
            observe(key, importing, verified / name, app_uid)
        observe("prepared_receipt", started, work / "prepared.json", app_uid)
        return {"state": "observed", **milestones}
    except (OSError, ValueError):
        return {"state": "unavailable"}


def prepared_evidence(root, revision, *, root_uid, app_uid):
    """Compare private fixed evidence and read only SQLite integrity/generation."""
    if not re.fullmatch("[a-f0-9]{40}", revision):
        return {"state": "unavailable"}
    retry_name = "transition-v4-retry-" + revision
    attempt_name = retry_name if os.path.lexists(root / retry_name) else "transition-v4"
    milestones = transition_milestones(root, root_uid=root_uid, app_uid=app_uid, attempt_name=attempt_name)
    if milestones.get("prepared_receipt") is not True:
        return {"state": "not_prepared"}

    def regular(path, uid, limit):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077
                or info.st_nlink != 1 or not 0 < info.st_size <= limit):
            raise ValueError("unsafe private evidence")
        return path

    def private_dir(path, uid):
        info = path.lstat()
        return stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077

    def digest(path, uid):
        with regular(path, uid, 1024**3).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def record(path, uid):
        return json.loads(regular(path, uid, 65536).read_bytes())

    try:
        work = root / attempt_name / "custody/pre-4.0"
        verified = work / "verified"
        before = digest(root / attempt_name / "before.sqlite", app_uid)
        receipt = record(work / "prepared.json", app_uid)
        files = ("candidate.sqlite", "manifest.json", "archive.sqlite", "private-report.json")
        hashes = {name: digest(verified / name, app_uid) for name in files}
        manifest = record(verified / "manifest.json", app_uid)
        result = {"state": "observed", "receipt_matches": receipt == {"before": before, "verified": hashes},
                  "archive_matches": manifest["snapshot_sha256"] == hashes["archive.sqlite"],
                  "inventory_ok": manifest["integrity"] == "ok" and manifest["foreign_key_errors"] == 0}
        candidate = verified / "candidate.sqlite"
        if any(os.path.lexists(str(candidate) + suffix) for suffix in ("-wal", "-shm", "-journal")):
            result["candidate_check"] = "sidecars"
        else:
            db = None
            try:
                db = sqlite3.connect(candidate.as_uri() + "?mode=ro&immutable=1", uri=True)
                db.execute("PRAGMA query_only=ON")
                result["candidate_check"] = ("ok" if db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                                             and db.execute("SELECT generation FROM base_schemageneration").fetchall() == [(4,)]
                                             else "invalid")
            except sqlite3.Error:
                result["candidate_check"] = "sqlite_error"
            finally:
                if db is not None:
                    db.close()
        if not re.fullmatch("[a-f0-9]{40}", revision):
            raise ValueError("invalid revision")
        records = [p for p in root.glob(revision + "-*")
                   if private_dir(p, root_uid) and os.path.lexists(p / "rolled-back.json")]
        if len(records) != 1:
            result["rollback_image"] = "unavailable"
            return result
        prior = records[0]
        regular(prior / "rolled-back.json", root_uid, 65536)
        result["snapshot_matches"] = digest(prior / "before.sqlite3", root_uid) == before
        failed = prior / "db.sqlite3"
        if os.path.lexists(failed):
            failed_hash = digest(failed, app_uid)
            result["rollback_image"] = ("candidate" if failed_hash == hashes["candidate.sqlite"]
                                        else "before" if failed_hash == before else "other")
        else:
            result["rollback_image"] = "absent"
        return result
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "unavailable"}


def preparation_manager_outcome(root, revision, *, root_uid):
    """Return only the fixed system manager outcome around the recorded rollback."""
    try:
        if not re.fullmatch("[a-f0-9]{40}", revision):
            return "unavailable"
        ri = root.lstat()
        if not stat.S_ISDIR(ri.st_mode) or ri.st_uid != root_uid or ri.st_mode & 0o077:
            return "unavailable"
        records = list(root.glob(revision + "-*"))
        if len(records) != 1:
            return "unavailable"
        info = records[0].lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o077:
            return "unavailable"
        rollback = (records[0] / "rolled-back.json").lstat()
        if (not stat.S_ISREG(rollback.st_mode) or rollback.st_uid != root_uid
                or rollback.st_mode & 0o077 or rollback.st_nlink != 1):
            return "unavailable"
        unit = "arthexis-store-preparation.service"
        end = int(rollback.st_mtime) + 2
        proc = subprocess.run(
            ["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=json",
             "--output-fields=_PID,MESSAGE,UNIT,UNIT_RESULT,EXIT_CODE,EXIT_STATUS,JOB_RESULT",
             "--since=@" + str(end - 900), "--until=@" + str(end), "--lines=80",
             "_PID=1", "UNIT=" + unit], capture_output=True, text=True, timeout=8)
        if proc.returncode or len(proc.stdout) > 262144:
            return "unavailable"
        outcome = "no_terminal_event"
        for line in proc.stdout.splitlines():
            event = json.loads(line)
            if (event.get("_PID") != "1" or event.get("UNIT") != unit):
                continue
            msg = event.get("MESSAGE")
            if event.get("UNIT_RESULT") in ("exit-code", "signal", "timeout", "oom-kill"):
                outcome = "failed"
            elif msg == unit + ": Deactivated successfully.":
                outcome = "successful_exit"
            elif isinstance(msg, str) and re.fullmatch(re.escape(unit) + r": Failed with result '(exit-code|signal|timeout|oom-kill)'\.", msg):
                outcome = "failed"
        return outcome
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return "unavailable"


def writer_inventory(database, proc, *, app_uid):
    """Read only fd metadata for this exact inode; never output PIDs, paths or args."""
    info = database.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != app_uid:
        return {"state": "unavailable"}
    counts = {}
    complete = True
    examined = 0
    processes = sorted(proc.glob("[0-9]*"))
    if len(processes) > 4096:
        return {"state": "unavailable"}
    for process in processes:
        try:
            owner = process.stat().st_uid
            descriptors = list((process / "fd").iterdir())
        except FileNotFoundError:
            continue
        except OSError:
            complete = False
            continue
        for fd in descriptors:
            examined += 1
            if examined > 32768:
                return {"state": "unavailable"}
            try:
                if not os.path.samestat(info, fd.stat()):
                    continue
                flags_text = (process / "fdinfo" / fd.name).read_text()
                flags = int(next(line.split()[1] for line in flags_text.splitlines()
                                 if line.startswith("flags:")), 8)
                cgroup = (process / "cgroup").read_text()
                category = ("root" if owner == 0 else "app_other" if owner == app_uid else "other_uid")
                if owner == app_uid:
                    for key, pattern in (("web", "/arthexis.service"),
                                         ("mail", "/arthexis-mail.service"),
                                         ("drive", "/arthexis-drive@"),
                                         ("publications", "/arthexis-publications@")):
                        if pattern in cgroup:
                            category = key
                            break
                access = "read" if flags & os.O_ACCMODE == os.O_RDONLY else "write"
                label = category + "_" + access
                counts[label] = counts.get(label, 0) + 1
            except FileNotFoundError:
                continue
            except (OSError, ValueError, IndexError, StopIteration):
                complete = False
    if not os.path.samestat(info, database.lstat()):
        return {"state": "unavailable"}
    return {"state": "observed" if complete else "partial", "holders": counts}


def writer_starts_during_preparation(root, revision, *, root_uid, app_uid):
    """Count only fixed service manager start results during the retained retry."""
    try:
        if not re.fullmatch("[a-f0-9]{40}", revision):
            return {"state": "unavailable"}
        attempt_name = "transition-v4-retry-" + revision
        if transition_milestones(root, root_uid=root_uid, app_uid=app_uid,
                                 attempt_name=attempt_name).get("before_image") is not True:
            return {"state": "unavailable"}
        records = list(root.glob(revision + "-*"))
        if len(records) != 1:
            return {"state": "unavailable"}
        info = records[0].lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o077:
            return {"state": "unavailable"}
        rollback = (records[0] / "rolled-back.json").lstat()
        if (not stat.S_ISREG(rollback.st_mode) or rollback.st_uid != root_uid
                or rollback.st_mode & 0o077 or rollback.st_nlink != 1):
            return {"state": "unavailable"}
        image = (root / attempt_name / "before.sqlite").lstat()
        start, end = int(image.st_mtime), int(rollback.st_mtime)
        if not 0 < end - start <= 1800:
            return {"state": "unavailable"}
        calls = subprocess.run(
            ["/usr/bin/journalctl", "--quiet", "--no-pager", "--output=json",
             "--output-fields=_PID,UNIT,JOB_TYPE,JOB_RESULT",
             "--since=@" + str(start), "--until=@" + str(end), "--lines=1000", "_PID=1"],
            capture_output=True, text=True, timeout=8)
        if calls.returncode or len(calls.stdout) > 524288:
            return {"state": "unavailable"}
        counts = {}
        for line in calls.stdout.splitlines():
            row = json.loads(line)
            unit = row.get("UNIT")
            if (row.get("_PID") != "1" or row.get("JOB_TYPE") != "start"
                    or row.get("JOB_RESULT") != "done" or not isinstance(unit, str)):
                continue
            category = {"arthexis.service": "web", "arthexis-mail.service": "mail",
                        "arthexis-drive.socket": "drive_socket",
                        "arthexis-publications.socket": "publication_socket"}.get(unit)
            if unit.startswith("arthexis-drive@"):
                category = "drive_instance"
            elif unit.startswith("arthexis-publications@"):
                category = "publication_instance"
            if category:
                counts[category] = counts.get(category, 0) + 1
        return {"state": "observed" if calls.stdout else "no_events", "starts": counts}
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return {"state": "unavailable"}


def active_writer_guards():
    """Read effective unit properties, returning only a fixed boolean per unit."""
    units = ("arthexis.service", "arthexis-mail.service", "arthexis-drive.socket",
             "arthexis-drive@.service", "arthexis-publications.socket")
    result = {}
    for unit in units:
        try:
            call = subprocess.run(["systemctl", "show", unit, "-p", "Conditions", "--value"],
                                  capture_output=True, text=True, timeout=4)
            if call.returncode or len(call.stdout) > 16384:
                result[unit] = "unavailable"
            else:
                result[unit] = ("/opt/arthexis/.activation-pending" in call.stdout
                                or "/opt/arthexis/.writer-fence" in call.stdout)
        except (OSError, subprocess.SubprocessError):
            result[unit] = "unavailable"
    return result


def ordinary_activation_evidence(backup_root, revision, active, *, root_uid):
    """Summarize a single product-owned successful receipt, never its private content."""
    missing = {"state": "unavailable"}

    def private_directory(path):
        info = path.lstat()
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == root_uid
                and stat.S_IMODE(info.st_mode) == 0o700)

    def read_private(path):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != root_uid
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                    or info.st_size > 8192 or not os.path.samestat(info, path.lstat())):
                raise ValueError("unavailable")
            data = stream.read(8193)
            if len(data) > 8192 or not os.path.samestat(info, path.lstat()):
                raise ValueError("unavailable")
            return data

    def typed_report(path):
        result = json.loads(read_private(path))
        if (not isinstance(result, dict)
                or set(result) != {"state", "changed", "plan_sha256", "database_sha256", "pending"}
                or type(result["pending"]) is not int or result["pending"] < 0
                or type(result["changed"]) is not bool
                or result["state"] not in ("pending", "ready", "migrated")
                or not all(isinstance(result[key], str) and re.fullmatch(r"[a-f0-9]{64}", result[key])
                           for key in ("plan_sha256", "database_sha256"))):
            raise ValueError("unavailable")
        return result

    try:
        if (not re.fullmatch(r"[a-f0-9]{40}", revision) or active.parent.name != revision
                or active.name != "source" or not private_directory(backup_root)):
            return missing
        matches = []
        for path in backup_root.glob(revision + "-*"):
            if not private_directory(path):
                return missing
            if os.path.lexists(path / "activated.json"):
                matches.append(path)
        if len(matches) != 1:
            return missing
        evidence = matches[0]
        lines = read_private(evidence / "activated.json").splitlines()
        if len(lines) != 2:
            return missing
        record, custody = (json.loads(line) for line in lines)
        if (record.get("target") != str(active) or custody.get("evidence") != str(evidence)
                or custody.get("backup") not in (None, str(evidence / "before.sqlite3"))):
            return missing
        controller = record.get("controller")
        if controller is None:
            return {"state": "legacy"}
        if (not isinstance(controller, dict) or set(controller) != {"source", "core"}
                or controller["source"] not in ("installed", "bundled")
                or not isinstance(controller["core"], str)
                or not re.fullmatch(r"[0-9]+[.][0-9]+([.][0-9]+)?", controller["core"])):
            return missing
        plan = typed_report(evidence / "migration-plan.json")
        applied = typed_report(evidence / "migration-applied.json")
        verified = typed_report(evidence / "migration-verified.json")
        # This is receipt consistency, not a new app lifecycle operation.
        # Do not reopen/hash the live DB or expose its digests.
        if (plan["state"] not in ("pending", "ready") or applied["state"] not in ("migrated", "ready")
                or verified["state"] != "ready" or applied["pending"] != 0 or verified["pending"] != 0
                or applied["changed"] != (plan["pending"] > 0)
                or applied["plan_sha256"] != verified["plan_sha256"]):
            return missing
        return {"state": "observed", "controller": controller,
                "planned_pending": plan["pending"], "remaining": verified["pending"],
                "migration_changed": applied["changed"], "typed_receipts": True}
    except (OSError, ValueError, UnicodeError, AttributeError, KeyError, TypeError):
        return missing


root = Path("/opt/arthexis")
diagnostic = read_diagnostic(root / ".activation-diagnostic.json")
if isinstance(diagnostic, tuple):
    print("ABB_FAILURE", *diagnostic)
elif diagnostic is not None:
    print("ABB_FAILURE unavailable")
active = (root / "current").resolve(strict=True)
revision = active.parent.name
assert re.fullmatch("[0-9a-f]{40}", revision)
publication = (active / "scripts/publications-provider-bridge.py").is_file()
kind = "publications" if publication else "drive"
bridge = str(active / ("scripts/" + kind + "-provider-bridge.py"))
expected = dict(source_id="arthexis", executable=bridge, revision=revision, argv=[bridge])
manifest = Path("/etc/gway-mcp-providers/arthexis.json")
if manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size <= 8192:
    binding = json.loads(manifest.read_bytes())
    print("ABB_BINDING", kind, "matches", binding == expected,
          "root", manifest.stat().st_uid == 0, "protected", not bool(manifest.stat().st_mode & 0o022),
          "executable", os.access(bridge, os.X_OK), "pinned", binding.get("revision") == revision)
else:
    print("ABB_BINDING unavailable")
print("ABB_PENDING", os.path.lexists(root / ".activation-pending"))
print("ABB_WRITER_FENCE", os.path.lexists(root / ".writer-fence"))
print("ABB_TRANSITION", json.dumps(transition_milestones(
    Path("/var/lib/arthexis-backups"), root_uid=0, app_uid=pwd.getpwnam("arthexis").pw_uid),
    sort_keys=True, separators=(",", ":")))
pins = json.loads(Path("/etc/gway-remote/abb-deployments.json").read_bytes())["applications"]
declared = pins["arthexis"]
assert re.fullmatch("[0-9a-f]{40}", declared)
app_uid = pwd.getpwnam("arthexis").pw_uid
retry_name = "transition-v4-retry-" + declared
backup_root = Path("/var/lib/arthexis-backups")
if os.path.lexists(backup_root / retry_name):
    print("ABB_RETRY_TRANSITION", json.dumps(transition_milestones(
        backup_root, root_uid=0, app_uid=app_uid, attempt_name=retry_name),
        sort_keys=True, separators=(",", ":")))
print("ABB_WRITER_INVENTORY", json.dumps(writer_inventory(
    Path("/var/lib/arthexis/db.sqlite3"), Path("/proc"), app_uid=app_uid),
    sort_keys=True, separators=(",", ":")))
print("ABB_WRITER_GUARDS", json.dumps(active_writer_guards(), sort_keys=True, separators=(",", ":")))
print("ABB_WRITER_STARTS", json.dumps(writer_starts_during_preparation(
    backup_root, declared, root_uid=0, app_uid=app_uid), sort_keys=True, separators=(",", ":")))
print("ABB_PREPARED_EVIDENCE", json.dumps(prepared_evidence(
    Path("/var/lib/arthexis-backups"), declared, root_uid=0,
    app_uid=pwd.getpwnam("arthexis").pw_uid), sort_keys=True, separators=(",", ":")))
print("ABB_PREPARATION_MANAGER", preparation_manager_outcome(
    Path("/var/lib/arthexis-backups"), declared, root_uid=0))
release = root / "releases" / declared
records = list(Path("/var/lib/arthexis-backups").glob(declared + "-*"))
print("ABB_STAGING", "complete", (release / ".complete").is_file(),
      "static", (release / ".static-ready").is_file(),
      "backup", any((p / "before.sqlite3").is_file() for p in records),
      "rollback", any((p / "rolled-back.json").is_file() for p in records),
      "activated", any((p / "activated.json").is_file() for p in records))
print("ABB_ORDINARY_ACTIVATION", json.dumps(ordinary_activation_evidence(backup_root, declared, active, root_uid=0),
    sort_keys=True, separators=(",", ":")))
for unit in ("arthexis.service", "arthexis-mail.timer", "arthexis-mail.service",
             "arthexis-drive.socket", "arthexis-publications.socket"):
    states = []
    for verb in ("is-active", "is-enabled"):
        r = subprocess.run(["systemctl", verb, unit], capture_output=True, text=True, timeout=5)
        state = r.stdout.strip()
        states.append(state if state in ("active", "inactive", "failed", "enabled", "disabled",
                                         "static", "masked", "not-found", "activating") else "unknown")
    print("ABB_UNIT", unit, *states)
STATUS
