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
import json, os, pathlib, re, subprocess
from pathlib import Path

root = Path("/opt/arthexis")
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
