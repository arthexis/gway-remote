"""Read-only Pi power and scheduling diagnostics. No watchdog device access."""
from collections import deque
import json
import os
from pathlib import Path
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
    return dict(io_busy_permille=percent(delta[9], elapsed_ms),
                io_mean_us=(delta[3] + delta[7]) * 1000 // count if count else None)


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
    prev_disk = prev_cpu = alarm = None
    last = cpu_due = temp_due = log_due = 0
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
            last = now
            rows.append(dict(row, tick=now, epoch=int(time.time())))
            while rows[0]["tick"] <= now-300:
                rows.popleft()
            data = validate(summary(rows, boot, reset))
            save(runtime(), "summary.json", data)
            if now >= log_due:
                save(runtime(), "window.json", list(rows))
                print(json.dumps(data, sort_keys=True), flush=True)
                log_due = now+60
            state = (row["uv"], row["flags"], *(row["usb"+str(i)] for i in range(1, 5)),
                     row["watchdog_s"] is not None and row["watchdog_s"] <= 4, gap > 4500)
            if state != alarm:
                print(json.dumps(dict(row, boot=boot, rsts=reset)), flush=True)
                alarm = state
        time.sleep(max(.05, 1 - (time.monotonic()-now)))


if __name__ == "__main__":
    main()
