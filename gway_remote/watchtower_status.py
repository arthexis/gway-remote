"""Local observations only. No registry, credentials, remote transport or DB opens."""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import threading
import time

_LIMIT = 2**63 - 1
_SLOT = threading.BoundedSemaphore(1)
_UNITS = ("gway-mcp-gateway.service", "gway-mcp-link.service")
_DEADLINE = 1.5


def _read(name):
    with open(name, "rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError
    return data.decode("ascii")


def _count(value):
    n = int(value)
    if not 0 <= n <= _LIMIT:
        raise ValueError
    return n


def _ratio(value, ceiling):
    n = float(value)
    if not math.isfinite(n) or not 0 <= n <= ceiling:
        raise ValueError
    return n


def _memory():
    fields = {}
    for line in _read("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            n, unit = value.split()
            if unit != "kB":
                raise ValueError
            fields[key] = _count(int(n) * 1024)
    total, available = fields["MemTotal"], fields["MemAvailable"]
    swap, free = fields["SwapTotal"], fields["SwapFree"]
    if not total or available > total or free > swap:
        raise ValueError
    return dict(total_bytes=total, available_bytes=available,
                swap_total_bytes=swap, swap_used_bytes=swap-free)


def _activity():
    values = dict(line.split() for line in _read("/proc/vmstat").splitlines())
    return dict(pages_in_since_boot=_count(values["pswpin"]),
                pages_out_since_boot=_count(values["pswpout"]))


def _psi(resource):
    for line in _read("/proc/pressure/" + resource).splitlines():
        if line.startswith("some "):
            fields = dict(pair.split("=") for pair in line.split()[1:])
            return {"some_avg10_percent": _ratio(fields["avg10"], 100)}
    raise ValueError


def _disk(path):
    fs = os.statvfs(path)
    total = _count(fs.f_blocks * fs.f_frsize)
    free = _count(fs.f_bavail * fs.f_frsize)
    if free > total or not total:
        raise ValueError
    return dict(total_bytes=total, available_bytes=free)


def _size(path):
    info = Path(path).lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    return _count(info.st_size)


def _services():
    result = subprocess.run(
        ["/usr/bin/systemctl", "--no-pager", "--no-ask-password", "show",
         "--property=ActiveState", "--value", *_UNITS],
        timeout=0.6, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env={"LC_ALL": "C"})
    states = result.stdout.decode("ascii").split()
    if len(states) != 2 or not set(states) <= {
            "active", "inactive", "failed", "reloading", "activating", "deactivating"}:
        raise ValueError
    return dict(zip(("gateway", "link"), states))


def _collect():
    facts, missing = {}, {}

    def observe(key, getter, *args):
        try:
            facts[key] = getter(*args)
        except PermissionError:
            missing[key] = "denied"
        except subprocess.TimeoutExpired:
            missing[key] = "timeout"
        except (OSError, subprocess.SubprocessError):
            missing[key] = "unavailable"
        except (ValueError, IndexError, KeyError, TypeError, OverflowError):
            missing[key] = "invalid"

    observe("logical_cpus", lambda: _count(os.cpu_count()))
    observe("load_1m", lambda: _ratio(_read("/proc/loadavg").split()[0], 10**9))
    observe("memory", _memory)
    observe("swap_activity", _activity)
    for resource in ("cpu", "memory", "io"):
        observe("psi_" + resource, _psi, resource)
    observe("root", _disk, "/")
    observe("feed_volume", _disk, "/var/lib/gwayfeed")
    for name, path in (("feed", "/var/lib/gwayfeed/events.sqlite3"),
                       ("request_queue", "/var/lib/gwayfeed/operator-requests/requests.sqlite3")):
        observe(name + "_bytes", _size, path)
        observe(name + "_wal_bytes", _size, path + "-wal")
    observe("services", _services)
    return facts, missing


def snapshot():
    start = time.monotonic()
    stamp = datetime.now(timezone.utc).isoformat()
    result = {"schema": 1, "scope": "host", "observed_at": stamp, "max_age_seconds": 10}
    output = []

    def worker():
        try:
            output.append(_collect())
        finally:
            _SLOT.release()

    reason = "busy"
    if _SLOT.acquire(blocking=False):
        thread = threading.Thread(target=worker, daemon=True)
        try:
            thread.start()
        except RuntimeError:
            _SLOT.release()
            reason = "unavailable"
        else:
            thread.join(_DEADLINE)
            reason = "timeout" if thread.is_alive() else "unavailable"
    elapsed = time.monotonic() - start
    if output and 0 <= elapsed <= _DEADLINE:
        facts, missing = output[0]
        result.update(state="partial" if missing else "ok", metrics=facts,
                      unavailable=missing, duration_ms=int(elapsed * 1000))
        if len(json.dumps(result)) <= 4096:
            return result
        reason = "oversize"
    elif elapsed > _DEADLINE or elapsed < 0:
        reason = "stale"
    return dict(result, state="unavailable", metrics={}, unavailable={"snapshot": reason})


def display(report):
    m = report["metrics"]
    mem = m.get("memory", {})
    return (f"Watchtower {report['state']} at {report['observed_at']} | "
            f"CPUs {m.get('logical_cpus', '?')} load {m.get('load_1m', '?')} | "
            f"RAM available {mem.get('available_bytes', '?')} B | "
            f"swap used {mem.get('swap_used_bytes', '?')} B | "
            f"services {m.get('services', '?')}")
