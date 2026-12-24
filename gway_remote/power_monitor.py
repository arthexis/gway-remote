"""Read-only Pi power and scheduling diagnostics. No watchdog device access."""
from collections import deque
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import time

NODE = "gway-001"
LOW = ("watchdog_s", "available_kib")
HIGH = ("uv", "cpu_permille", "swap_kib", "temp_mc", "io_busy_permille",
        "io_mean_us", "io_pending", "gap_ms", "usb1", "usb2", "usb3", "usb4")
KEYS = set(LOW + HIGH) | {"flags", "rsts", "samples", "epoch", "uptime", "boot", "missing"}


def number(path, base=10):
    try:
        return int(Path(path).read_text().strip(), base)
    except (OSError, ValueError):
        return None


def throttle():
    try:
        result = subprocess.run(["/usr/bin/vcgencmd", "get_throttled"], timeout=0.7,
                                check=True, capture_output=True, text=True)
        return int(result.stdout.strip().split("=", 1)[1], 16)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def percent(part, total):
    return min(1000, max(0, part * 1000 // total)) if total > 0 else None


def disk_delta(old, new, elapsed_ms):
    # Aggregate completed reads/writes. Not a per-request latency percentile.
    delta = [b - a for a, b in zip(old, new)]
    if min(delta[i] for i in (0, 3, 4, 7, 9)) < 0:
        return {}
    count = delta[0] + delta[4]
    if elapsed_ms <= 0:
        return {}
    return dict(read_mean_us=delta[3]*1000//delta[0] if delta[0] else None,
                write_mean_us=delta[7]*1000//delta[4] if delta[4] else None,
                queue_milli=delta[10]*1000//elapsed_ms if len(delta)>10 and delta[10]>=0 else None,
                io_busy_permille=percent(delta[9], elapsed_ms),
                io_mean_us=(delta[3] + delta[7]) * 1000 // count if count else None)


# These fields stay on the canary. Do not change the relay or admission schema.
def pressure():
    try:
        totals = {}
        for line in Path("/proc/pressure/io").read_text().splitlines():
            kind, *fields = line.split()
            totals[kind] = int(dict(f.split("=") for f in fields)["total"])
        return totals["some"], totals["full"]
    except (OSError, ValueError, KeyError):
        return None


def process_snapshot(root=Path("/proc"), limit=512):
    # Read only visible processes. Never collect argv, paths or environment.
    visible = {}
    skipped = scanned = 0
    with os.scandir(root) as entries:
        for entry in entries:
            if not entry.name.isdecimal() or int(entry.name) == os.getpid():
                continue
            if scanned >= limit:
                return visible, skipped, True
            scanned += 1
            base = root / entry.name
            try:
                # Field 22 disambiguates PID reuse. Read stat after the I/O counters.
                first = (base / "stat").read_bytes().rsplit(b")", 1)[1].split()[19]
                fields = dict(line.split(": ", 1) for line in (base / "io").read_text().splitlines())
                raw, rest = (base / "stat").read_bytes().rsplit(b")", 1)
                if first != rest.split()[19]:
                    skipped += 1
                    continue
                comm = raw.partition(b"(")[2][:15].decode("ascii", "replace")
                name = re.sub(r"[^a-zA-Z0-9._+-]", "_", comm)
                visible[(int(entry.name), int(first), name)] = (
                    int(fields["read_bytes"]), int(fields["write_bytes"]))
            except (OSError, ValueError, IndexError, KeyError):
                skipped += 1
    return visible, skipped, False


def top_io(old, new):
    rows = []
    for key in old.keys() & new.keys():
        read, write = (a-b for a, b in zip(new[key], old[key]))
        if min(read, write) >= 0 and read + write:
            rows.append(dict(pid=key[0], start_ticks=key[1], comm=key[2],
                             read_bytes=read, write_bytes=write))
    return sorted(rows, key=lambda r: r["read_bytes"] + r["write_bytes"], reverse=True)[:5]


DEVICE = re.compile(r"\b(?:mmc(?:blk)?0(?:p\d+)?|sdhci\w*)\b", re.I)
FAULT = re.compile(r"error|fail|timeout|timed out|crc|reset|abort|corrupt|retry|retries", re.I)


def mmc_events(start, end):
    # Only completed seconds. Discard the raw kernel text immediately.
    try:
        result = subprocess.run(
            ["/usr/bin/journalctl", "-q", "-k", "-b", "--no-pager", "-n", "65",
             "-o", "short-unix", "--since=@" + str(start), "--until=@" + str(end-1) + ".999999"],
            timeout=1.5, capture_output=True, check=True)
        lines = result.stdout.decode("utf8", "replace").splitlines()
        events = []
        for line in lines[-64:]:
            if DEVICE.search(line) and FAULT.search(line):
                events.append(dict(epoch=int(line.split(".", 1)[0]),
                                   kind=FAULT.search(line).group().lower()))
        return dict(since=start, until=end, count=len(events),
                    recent=events[-8:], truncated=len(lines) > 64)
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(since=start, until=end, count=None, recent=[], truncated=None)


class IOObserver:
    def __init__(self):
        self.processes = self.psi = self.cpu = None
        self.last = None
        self.cursor = int(time.time())

    def sample(self, now, epoch):
        info = {}
        current = pressure()
        if current and self.psi and now > self.last:
            elapsed = round((now-self.last)*1000000)
            for name, a, b in zip(("some", "full"), current, self.psi):
                if a >= b:
                    info["psi_" + name + "_permille"] = percent(a-b, elapsed)
        self.psi = current
        info["psi_available"] = current is not None
        try:
            lines = Path("/proc/stat").read_text().splitlines()
            ticks = list(map(int, lines[0].split()[1:9]))
            total, wait = sum(ticks), ticks[4]
            if self.cpu and wait >= self.cpu[1]:
                info["iowait_permille"] = percent(wait-self.cpu[1], total-self.cpu[0])
            self.cpu = total, wait
            info["blocked"] = int(next(l for l in lines if l.startswith("procs_blocked ")).split()[1])
        except (OSError, IndexError, ValueError, StopIteration):
            self.cpu = None
        self.last = now
        if self.processes is None or now-self.process_time >= 10:
            try:
                snap, skipped, truncated = process_snapshot()
                if self.processes is not None:
                    info["process_io"] = dict(top=top_io(self.processes, snap),
                        elapsed_ms=round((now-self.process_time)*1000),
                        visible=len(snap), skipped=skipped, truncated=truncated)
                self.processes, self.process_time = snap, now
            except OSError:
                self.processes = None
        if epoch < self.cursor:
            self.cursor = epoch
        if epoch-self.cursor >= 30:
            info["mmc"] = mmc_events(max(epoch-60, self.cursor), epoch)
            self.cursor = epoch
        return info


def io_report(rows, boot):
    peaks = {}
    for key in ("io_busy_permille", "read_mean_us", "write_mean_us", "queue_milli",
                "iowait_permille", "blocked", "psi_some_permille", "psi_full_permille"):
        peak = max((r for r in rows if r.get(key) is not None), key=lambda r: r[key], default=None)
        peaks[key] = dict(value=peak[key], epoch=peak["epoch"]) if peak else None
    candidates = [dict(task, epoch=row["epoch"]) for row in rows
                  for task in row.get("process_io", {}).get("top", [])]
    return dict(boot=boot, epoch=rows[-1]["epoch"], peaks=peaks,
                psi_available=rows[-1]["psi_available"],
                top=sorted(candidates, key=lambda r: r["read_bytes"]+r["write_bytes"], reverse=True)[:5],
                mmc=[r["mmc"] for r in rows if "mmc" in r])


def counters():
    data = {}
    try:
        with open("/proc/stat") as stream:
            cpu = list(map(int, stream.readline().split()[1:9]))
        data["cpu"] = (sum(cpu), cpu[3] + cpu[4])
        mem = {line.split(":")[0]: int(line.split()[1])
               for line in Path("/proc/meminfo").read_text().splitlines()}
        data.update(available_kib=mem["MemAvailable"], swap_kib=mem["SwapTotal"]-mem["SwapFree"])
    except (OSError, ValueError, IndexError, KeyError):
        pass
    return data


def summary(rows, boot, reset):
    out = dict(boot=boot, rsts=reset, samples=len(rows), epoch=int(time.time()),
               uptime=int(time.monotonic()), missing=0, flags=None)
    for key in LOW + HIGH:
        values = [r[key] for r in rows if r.get(key) is not None]
        out[key] = (min if key in LOW else max)(values, default=None)
    for row in rows:
        if row.get("flags") is not None:
            out["flags"] = (out["flags"] or 0) | row["flags"]
        if any(row.get(k) is None for k in ("flags", "uv", "watchdog_s", "io_pending")):
            out["missing"] += 1
    return out


def validate(data):
    if (type(data) is not dict or set(data) != KEYS
            or any(v is not None and (type(v) is not int or not 0 <= v < 2**63)
                   for v in data.values())
            or any(data[k] is None for k in ("boot", "epoch", "uptime", "samples", "missing"))
            or not 1 <= data["samples"] <= 151 or data["missing"] > data["samples"]
            or data["uv"] not in (None, 0, 1)):
        raise ValueError("invalid power sample")
    return data


def runtime():
    return Path("/run/user") / str(os.getuid()) / "gway-power-monitor"


def save(folder, name, data):
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(f.name, folder / name)


def read_snapshot():
    folder = runtime()
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe monitor directory")
    fd = os.open(folder / "summary.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1
                or s.st_mode & 0o077 or s.st_size > 2048 or not 0 <= time.time()-s.st_mtime <= 12):
            raise ValueError("unsafe or stale monitor summary")
        data = validate(json.loads(f.read(2049)))
    if not 0 <= time.time() - data["epoch"] <= 13:
        raise ValueError("stale sample")
    return data


def fault_reasons(row, previous_usb):
    """Diagnostic capture thresholds only; never alter deployment admission."""
    reasons = {}
    for key, limit in (("read_mean_us", 1_000_000), ("write_mean_us", 1_000_000),
                       ("io_mean_us", 1_000_000), ("gap_ms", 4500),
                       ("iowait_permille", 500), ("blocked", 5),
                       ("psi_full_permille", 200)):
        value = row.get(key)
        if type(value) is int and value >= limit:
            reasons[key] = value
    if row.get("uv") == 1:
        reasons["uv"] = 1
    if type(row.get("flags")) is int and row["flags"] & 0xf:
        reasons["flags"] = row["flags"] & 0xf
    if type(row.get("watchdog_s")) is int and row["watchdog_s"] <= 6:
        reasons["watchdog_s"] = row["watchdog_s"]
    for i in range(1, 5):
        key = f"usb{i}"
        old, new = previous_usb.get(key), row.get(key)
        if type(old) is int and type(new) is int and new > old:
            reasons[key] = new - old
    mmc = row.get("mmc", {})
    if type(mmc.get("count")) is int and mmc["count"] > 0:
        reasons["mmc_count"] = mmc["count"]
    return reasons


class FaultGate:
    """Log a new fault category promptly, with at most one reminder per minute."""
    def __init__(self):
        self.active = set()
        self.last = None

    def emit(self, reasons, now):
        keys = set(reasons)
        due = bool(keys) and (bool(keys - self.active) or self.last is None or now - self.last >= 60)
        self.active = keys
        if due:
            self.last = now
        return due


def main():
    if socket.gethostname() != NODE:
        raise SystemExit("not the selected node")
    boot = int(Path("/proc/sys/kernel/random/boot_id").read_text()[:8], 16)
    try:
        reset = int.from_bytes(Path("/proc/device-tree/chosen/bootloader/rsts").read_bytes(), "big")
    except OSError:
        reset = None
    hw = {f.read_text().strip(): f.parent for f in Path("/sys/class/hwmon").glob("hwmon*/name")}
    rows = deque(maxlen=151)
    prev_disk = prev_cpu = None
    gate = FaultGate()
    previous_usb = {}
    last = cpu_due = temp_due = log_due = 0
    observer = IOObserver()
    slow = {}
    while True:
        now = time.monotonic()
        if now >= cpu_due:
            slow = counters()
            cpu = slow.pop("cpu", None)
            if cpu and prev_cpu:
                total = cpu[0]-prev_cpu[0]
                slow["cpu_permille"] = percent(total-cpu[1]+prev_cpu[1], total)
            prev_cpu = cpu
            cpu_due = now+5
        if now >= temp_due:
            temp = number(hw.get("cpu_thermal", Path("/nonexistent")) / "temp1_input")
            temp_due = now+10
        if now-last >= 2 or not last:
            gap = round((now-last)*1000) if last else 0
            row = dict(slow, gap_ms=gap, temp_mc=temp, flags=throttle(),
                       uv=number(hw.get("rpi_volt", Path("/nonexistent")) / "in0_lcrit_alarm"),
                       watchdog_s=number("/sys/class/watchdog/watchdog0/timeleft"))
            for i in range(1, 5):
                row["usb"+str(i)] = number(f"/sys/bus/usb/devices/1-1:1.0/1-1-port{i}/over_current_count")
            try:
                disk = list(map(int, Path("/sys/block/mmcblk0/stat").read_text().split()))
                row["io_pending"] = disk[8]
                if prev_disk:
                    row.update(disk_delta(prev_disk, disk, gap))
                prev_disk = disk
            except (OSError, ValueError, IndexError):
                prev_disk = None
            epoch = int(time.time())
            diagnostics = observer.sample(now, epoch)
            last = now
            rows.append(dict(row, tick=now, epoch=epoch, **diagnostics))
            while rows[0]["tick"] <= now-300:
                rows.popleft()
            data = validate(summary(rows, boot, reset))
            save(runtime(), "summary.json", data)
            if now >= log_due:
                save(runtime(), "window.json", list(rows))
                report = io_report(rows, boot)
                save(runtime(), "io.json", report)
                log_due = now+60
            reasons = fault_reasons({**row, **diagnostics}, previous_usb)
            previous_usb = {f"usb{i}": row.get(f"usb{i}") for i in range(1, 5)}
            if gate.emit(reasons, now):
                # journald's default SyslogLevelPrefix interprets <3> as error.
                # The usual health window remains available only in /run.
                print("<3>" + json.dumps(dict(boot=boot, epoch=epoch, monitor_fault=reasons),
                                         separators=(",", ":")), flush=True)
        time.sleep(max(.05, 1 - (time.monotonic()-now)))


if __name__ == "__main__":
    main()

