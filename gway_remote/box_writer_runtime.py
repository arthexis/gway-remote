"""Owner-side, live evidence for registered synchronous writers.

Only the independently pinned installation inventory assigns a program
to a lock and resource. Neither a quiet unit nor an open fd establishes
that contract. No command line or import is supplied by the inventory.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from .box_capture_scope import digest, require

_show = subprocess.run
METHOD = "held-writer-v1"
PROPERTIES = ("Id", "LoadState", "ActiveState", "SubState", "Job", "MainPID",
              "ControlPID", "ControlGroup", "NeedDaemonReload", "FragmentPath",
              "DropInPaths", "StateChangeTimestampMonotonic", "InvocationID",
              "KillMode")
HEX = re.compile("[0-9a-f]{64}")
NATIVE = {"publisher:agentops", "publisher:repo", "publisher:lcd_sound"}


def check(ok):
    require(ok, "writer-runtime-unverified")


def layout(source, writers):
    check(set(source) == {"method", "operations", "entries"} and source["method"] == METHOD)
    entries = source["entries"]
    check(type(entries) is list and 0 < len(entries) <= 128)
    check([e["operation"] for e in entries] == source["operations"])
    rows = {w["operation"]: w for w in writers}
    for entry in entries:
        check(set(entry) == {"operation", "binding", "programs", "unit", "outcome"})
        row = rows[entry["operation"]]
        check(row["kind"] in {"publish", "mutate", "schema"} and row["lock"]
              and entry["binding"] == digest(row) and entry["operation"] not in NATIVE)
        programs = entry["programs"]
        check(type(programs) is list and 0 < len(programs) <= 32)
        for pin in programs:
            check(set(pin) == {"path", "sha256"} and HEX.fullmatch(pin["sha256"]))
        unit = entry["unit"]
        if unit is not None:
            check(set(unit) - {"drop_in_paths"} == {"manager", "name", "fragment_sha256"}
                  and unit["manager"] in ("user", "system")
                  and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*\.service", unit["name"])
                  and HEX.fullmatch(unit["fragment_sha256"]))
            # The owner supplies the effective order and authenticates files
            # through existing program pins. Never enroll from systemctl.
            paths = unit.get("drop_in_paths", [])
            check(type(paths) is list and len(paths) < len(programs))
            for path in paths:
                check(type(path) is str and path.startswith("/") and path.isprintable()
                      and not any(c.isspace() for c in path) and "\\" not in path
                      and paths.count(path) == 1 and sum(p["path"] == path for p in programs) == 1)
        outcome = entry["outcome"]
        if outcome.get("publisher") in NATIVE:
            check(set(outcome) == {"publisher"} and row["resource"] == "@base")
            native = rows[outcome["publisher"]]
            check(native["kind"] == "publish" and native["resource"] == "@base"
                  and native["identity"] != row["identity"])
        else:
            # Sole synchronous mutation is one atomic regular-file replacement.
            # No database, tree, detached effects or multi-file transactions.
            check(set(outcome) == {"atomic_file", "binding_sha256"}
                  and row["resource"] != "@base" and row["kind"] == "mutate"
                  and HEX.fullmatch(outcome["binding_sha256"]))


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def measure(path, pin=None):
    path = Path(path)
    check(".." not in path.parts and path.is_absolute() and path.resolve(strict=True) == path)
    for parent in path.parents:
        info = parent.lstat()
        check(info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        first = os.fstat(fd)
        check(stat.S_ISREG(first.st_mode) and first.st_nlink == 1
              and first.st_uid in (0, os.geteuid()) and not first.st_mode & 0o022
              and (pin is None or first.st_size > 0) and 0 <= first.st_size <= 16*1024*1024)
        data = stream.read(first.st_size + 1)
        check(len(data) == first.st_size and _stamp(os.fstat(fd)) ==
              _stamp(first) == _stamp(path.lstat()))
    value = hashlib.sha256(data).hexdigest()
    check(pin is None or pin == value)
    return _stamp(first), value


def manager(unit, deadline):
    name = unit["name"]
    argv = ["/usr/bin/systemctl"]
    env = {"LC_ALL": "C"}
    if unit["manager"] == "user":
        argv.append("--user")
        runtime = "/run/user/" + str(os.geteuid())
        env.update(XDG_RUNTIME_DIR=runtime, DBUS_SESSION_BUS_ADDRESS="unix:path=" + runtime + "/bus")
    argv.extend(["show", "--all", "--property=" + ",".join(PROPERTIES), "--", name])
    budget = min(2, (deadline - time.monotonic_ns()) / 1e9)
    check(budget > 0)
    raw = _show(argv, stdin=subprocess.DEVNULL, check=True, timeout=budget,
                         capture_output=True, text=True, env=env).stdout
    check(len(raw) <= 16384 and len(raw.splitlines()) == len(PROPERTIES))
    row = dict(line.split("=", 1) for line in raw.splitlines())
    if row.get("Job") == "":
        # A blank human-readable Job is not evidence. Require the manager's
        # complete live job table, including waiting and queued transitions.
        jobs = _show(argv[:argv.index("show")] + ["list-jobs", "--plain", "--full",
                     "--no-pager", "--no-legend"], check=True, env=env, timeout=budget,
                     stdin=subprocess.DEVNULL, capture_output=True, text=True)
        check(not jobs.stderr and len(jobs.stdout) <= 1048576)
        for line in jobs.stdout.splitlines():
            parts = line.split()
            check(len(parts) >= 4 and parts[0].isdecimal() and parts[1] != name)
        row["Job"] = "0"
    check(set(row) == set(PROPERTIES) and row["Id"] == name
          and row["LoadState"] == "loaded" and row["NeedDaemonReload"] == "no"
          and row["DropInPaths"] == " ".join(unit.get("drop_in_paths", [])) and row["Job"] == "0"
          and row["ActiveState"] == "inactive" and row["SubState"] == "dead"
          and row["MainPID"] == row["ControlPID"] == "0"
          and not row["ControlGroup"] and row["KillMode"] in ("control-group", "mixed")
          and re.fullmatch("[0-9]+", row["StateChangeTimestampMonotonic"]))
    fragment = Path(row["FragmentPath"])
    check(fragment.name == name)
    return row, measure(fragment, unit["fragment_sha256"])


def sample(sources, writers, plan, native, deadline):
    members = {name: item for group in plan["groups"].values() for name, item in group["members"].items()}
    bindings = {w["operation"]: w for w in writers}
    result = {}
    for source in sources:
        layout(source, writers)
        for entry in source["entries"]:
            check(time.monotonic_ns() < deadline)
            operation = entry["operation"]
            check(operation not in result)
            row = bindings[operation]
            # The outer guard independently rechecks the actual kernel lock
            # immediately before and after this entire sample.
            info = Path(row["lock"]).lstat()
            check([info.st_dev, info.st_ino] == list(row["identity"]))
            programs = [measure(p["path"], p["sha256"]) for p in entry["programs"]]
            outcome = entry["outcome"]
            if "publisher" in outcome:
                state = native[outcome["publisher"]]
            else:
                member = members[row["resource"]]
                check(member["method"] == "stable-tree" and member["proof"] == "stable-tree-restore" and
                      member["binding_sha256"] == outcome["binding_sha256"])
                state = measure(outcome["atomic_file"])
            unit = manager(entry["unit"], deadline) if entry["unit"] is not None else None
            result[operation] = digest([row, programs, state, unit])
    return result

