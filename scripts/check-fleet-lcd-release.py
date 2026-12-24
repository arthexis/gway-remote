"""Compare optional 001 fleet LCD units with the checked-out release, read only."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1] / "deploy/systemd/user"
SERVICE = "gway-fleet-lcd.service"
TIMER = "gway-fleet-lcd.timer"


def properties(name):
    fields = "LoadState,FragmentPath,DropInPaths,NeedDaemonReload,ActiveState"
    if name == SERVICE:
        fields += ",ExecStart"
    runtime = f"/run/user/{os.getuid()}"
    output = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", "--all", "--property=" + fields, name],
        env={"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
             "LC_ALL": "C"}, capture_output=True, check=True, text=True, timeout=3,
    ).stdout
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def disk_state(path, expected):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "absent"
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o022
            or path.resolve(strict=True) != path):
        return "unmanaged"
    if info.st_size != len(expected) or path.read_bytes() != expected:
        return "different"
    return "match"


def loaded_state(path, values):
    if values.get("LoadState") == "not-found":
        return "absent"
    if values.get("LoadState") != "loaded":
        return "unknown"
    if values.get("FragmentPath") != str(path):
        return "unmanaged"
    if values.get("NeedDaemonReload") != "no":
        return "reload-or-review"
    if path.name == TIMER:
        return "active" if values.get("ActiveState") == "active" else "inactive"
    return "loaded"


def command_state(expected, values):
    commands = re.findall(r"^ExecStart=(.+)$", expected.decode(), re.MULTILINE)
    actual = re.findall(r"argv\[\]=([^;]+);", values.get("ExecStart", ""))
    if len(commands) != 1 or [item.strip() for item in actual] != commands:
        return "command-mismatch"
    return "match"


def inspect(directory, query=properties):
    report = {}
    for name in (SERVICE, TIMER):
        path = directory / name
        expected = (SOURCE / name).read_bytes()
        try:
            disk = disk_state(path, expected)
        except (OSError, RuntimeError):
            disk = "unknown"
        try:
            values = query(name)
            loaded = loaded_state(path, values)
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
            values = {}
            loaded = "unknown"
        report[name] = {"disk": disk, "manager": loaded}
        if loaded != "absent" or values.get("DropInPaths"):
            report[name]["drop_ins"] = ("unknown" if "DropInPaths" not in values
                                        else "present" if values["DropInPaths"] else "none")
            if name == SERVICE:
                report[name]["command"] = (command_state(expected, values)
                                            if values.get("ExecStart") else "unknown")
    if all(row == {"disk": "absent", "manager": "absent"} for row in report.values()):
        state = "absent"
    elif (report[SERVICE] == {"disk": "match", "manager": "loaded",
                             "drop_ins": "none", "command": "match"}
          and report[TIMER] == {"disk": "match", "manager": "active", "drop_ins": "none"}):
        state = "aligned"
    else:
        state = "review"
    return {"schema": "fleet-lcd-release/v1", "state": state, "units": report}


if __name__ == "__main__":
    result = inspect(Path.home() / ".config/systemd/user")
    print(json.dumps(result, sort_keys=True))
    sys.exit(1 if result["state"] == "review" else 0)
