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
             "before_image_drift", "candidate_install_failed"}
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

def transition_milestones(root, *, root_uid, app_uid):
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
        attempt = root / "transition-v4"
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
    milestones = transition_milestones(root, root_uid=root_uid, app_uid=app_uid)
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
        work = root / "transition-v4/custody/pre-4.0"
        verified = work / "verified"
        before = digest(root / "transition-v4/before.sqlite", app_uid)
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
print("ABB_TRANSITION", json.dumps(transition_milestones(
    Path("/var/lib/arthexis-backups"), root_uid=0, app_uid=pwd.getpwnam("arthexis").pw_uid),
    sort_keys=True, separators=(",", ":")))
pins = json.loads(Path("/etc/gway-remote/abb-deployments.json").read_bytes())["applications"]
declared = pins["arthexis"]
assert re.fullmatch("[0-9a-f]{40}", declared)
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
