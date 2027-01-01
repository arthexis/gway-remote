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
import json, os, pathlib, re, stat, subprocess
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
             "store_header_format", "activation_failed"}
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
pins = json.loads(Path("/etc/gway-remote/abb-deployments.json").read_bytes())["applications"]
declared = pins["arthexis"]
assert re.fullmatch("[0-9a-f]{40}", declared)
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
