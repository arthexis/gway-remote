"""Opt-in, local read-only telemetry. No monitor or hardware configuration."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

from .hardware_diagnostics import inspect as inspect_v1

MAX_FILESYSTEMS = 8
JOURNAL_LIMIT = 300
JOURNAL_MINUTES = 15
_SOURCE = re.compile(r"[A-Za-z0-9_.@:-]{1,128}\Z")


def validate_filesystems(paths):
    if len(paths) > MAX_FILESYSTEMS:
        raise ValueError("at most eight additional filesystem paths")
    if any(not isinstance(p, str) or not p.startswith("/") or
           len(p) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in p)
           for p in paths):
        raise ValueError("filesystem paths must be absolute and contain no control characters")
    return list(dict.fromkeys(paths))


def _cpu_times(path):
    try:
        with path.open(encoding="ascii") as stream:
            fields = stream.readline(4096).split()
        if len(fields) < 9 or fields[0] != "cpu":
            return None
        # Guest counters are already included in user/nice.
        values = tuple(int(v) for v in fields[1:9])
        return values if all(v >= 0 for v in values) else None
    except (OSError, UnicodeError, ValueError):
        return None


def cpu_utilization(path=Path("/proc/stat")):
    before = _cpu_times(path)
    if before is None:
        return None
    time.sleep(0.1)
    after = _cpu_times(path)
    if after is None:
        return None
    deltas = [b - a for a, b in zip(before, after)]
    total = sum(deltas)
    if total <= 0 or any(v < 0 for v in deltas):
        return None
    return round(100 * (total - deltas[3] - deltas[4]) / total, 1)


def _load():
    try:
        values = os.getloadavg()
        if len(values) == 3 and all(math.isfinite(v) and v >= 0 for v in values):
            return [round(v, 2) for v in values]
    except (OSError, AttributeError, ValueError):
        pass
    return None


def _hostname():
    try:
        return socket.gethostname().split(".")[0] or None
    except OSError:
        return None


def filesystem(path):
    result = {"path": path, "total_bytes": None, "used_bytes": None,
              "free_bytes": None, "used_percent": None, "free_percent": None}
    try:
        total, used, free = shutil.disk_usage(path)
        if total <= 0 or min(used, free) < 0 or used + free > total:
            return result
    except (OSError, ValueError):
        return result
    return dict(result, total_bytes=total, used_bytes=used, free_bytes=free,
                used_percent=round(100 * used / total, 1),
                free_percent=round(100 * free / total, 1))


def _presence(path):
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def interfaces(dev=Path("/dev"), sys=Path("/sys")):
    """Runtime exposure, not a promise of usable devices or boot configuration."""
    return {"i2c": _presence(dev / "i2c-1"),
            "spi": _presence(dev / "spidev0.0"),
            "uart": _presence(dev / "serial0"),
            "1wire": _presence(sys / "bus/w1/devices")}


def _command(args):
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              encoding="utf-8", errors="strict", check=False,
                              timeout=3, env=dict(os.environ, LC_ALL="C",
                                                  SYSTEMD_COLORS="0"))
        if proc.returncode or proc.stderr.strip() or len(proc.stdout) > 1_048_576:
            return None
        return proc.stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def journal_statistics():
    result = {"window_minutes": JOURNAL_MINUTES, "limit": JOURNAL_LIMIT,
              "sampled": None, "truncated": None, "errors": None,
              "warnings": None, "error_source": None}
    raw = _command(["journalctl", "--since=-15min", "--priority=warning",
                    "--lines=301", "--output=json",
                    "--output-fields=PRIORITY,SYSLOG_IDENTIFIER,_SYSTEMD_UNIT",
                    "--quiet", "--no-pager"])
    if raw is None:
        return result
    lines = raw.splitlines()
    if len(lines) > JOURNAL_LIMIT + 1:
        return result
    # journalctl prints the most recent N entries in chronological order.
    sample = lines[-JOURNAL_LIMIT:]
    errors = warnings = 0
    sources = Counter()
    try:
        for line in sample:
            entry = json.loads(line)
            priority = entry.get("PRIORITY")
            if not isinstance(priority, str) or priority not in "01234" or len(priority) != 1:
                return result
            if priority == "4":
                warnings += 1
            else:
                errors += 1
                source = entry.get("_SYSTEMD_UNIT") or entry.get("SYSLOG_IDENTIFIER")
                if isinstance(source, str) and _SOURCE.fullmatch(source):
                    sources[source] += 1
    except (ValueError, AttributeError, TypeError):
        return result
    return dict(result, sampled=len(sample), truncated=len(lines) > JOURNAL_LIMIT,
                errors=errors, warnings=warnings,
                error_source=min(sources, key=lambda s: (-sources[s], s)) if sources else None)


def failed_units():
    raw = _command(["systemctl", "list-units", "--all", "--state=failed",
                    "--plain", "--no-legend", "--no-pager"])
    if raw is None:
        return None
    units = set()
    for line in raw.splitlines():
        if not line.strip():
            continue
        fields = line.split(None, 4)
        if len(fields) < 4 or fields[2] != "failed":
            return None
        units.add(fields[0])
    return len(units)


def inspect_extended(paths=()):
    paths = validate_filesystems(paths)
    report = inspect_v1()
    mem = report["host"]["memory"]
    total, available = mem["total_bytes"], mem["available_bytes"]
    used = total - available if total is not None and available is not None and 0 <= available <= total else None
    report["extended"] = {
        "hostname": _hostname(),
        "cpu_used_percent": cpu_utilization(),
        "load_average_1_5_15": _load(),
        "memory_used_bytes": used,
        "filesystems": [filesystem(p) for p in dict.fromkeys(["/", *paths])],
        "gpio_interfaces": interfaces(),
        "journal": journal_statistics(),
        "failed_systemd_units": failed_units(),
    }
    return report


def format_extended(report):
    from .hardware_diagnostics import format_hardware
    # JSON formatting preserves explicit nulls, units, and escaped paths.
    return format_hardware(report) + "\nExtended telemetry:\n" + json.dumps(
        report["extended"], indent=2, sort_keys=True)
