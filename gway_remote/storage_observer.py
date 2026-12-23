"""Passive root-only companion to the gway-001 user monitor. No device opens."""
from collections import deque
import json
import os
from pathlib import Path
import re
import socket
import time

VM = ("nr_dirty", "nr_writeback", "nr_writeback_temp", "nr_dirtied", "nr_written",
      "nr_dirty_threshold", "nr_dirty_background_threshold")
UNIT = re.compile(r"[A-Za-z0-9_@.:-]+(?:\.service|\.scope)")
ROOT = Path("/run/gway-storage-observer")


def vmstat(path=Path("/proc/vmstat")):
    values = dict(line.split() for line in path.read_text().splitlines())
    return {key: int(values[key]) if key in values else None for key in VM}


def delta(before, after):
    return {k: v-before[k] for k, v in after.items() if k in before and v > before[k]}


def sd_bytes(path, device):
    for line in path.read_text().splitlines():
        fields = line.split()
        if fields and fields[0] == device:
            return int(dict(x.split("=", 1) for x in fields[1:])["wbytes"])
    return 0


def scan(device, proc=Path("/proc"), system=Path("/sys/fs/cgroup/system.slice")):
    units, writers = {}, {}
    stats = {"skipped": 0, "truncated": False, "unit_errors": 0}
    for i, path in enumerate(system.iterdir()):
        if i >= 384:
            stats["truncated"] = True
            break
        if not UNIT.fullmatch(path.name):
            continue
        try:
            units[(path.name, path.stat().st_ino)] = sd_bytes(path / "io.stat", device)
        except (OSError, KeyError, ValueError):
            stats["unit_errors"] += 1
    count = 0
    for path in proc.iterdir():
        if not path.name.isdecimal() or int(path.name) == os.getpid():
            continue
        if count >= 768:
            stats["truncated"] = True
            break
        count += 1
        try:
            raw, stat = (path / "stat").read_bytes().rsplit(b")", 1)
            start = int(stat.split()[19])
            name = re.sub(r"[^A-Za-z0-9_+.-]", "_", raw.partition(b"(")[2][:15].decode("ascii","replace"))
            status = dict(line.split(":", 1) for line in (path / "status").read_text().splitlines())
            uid = int(status["Uid"].split()[1])
            caps = bool(int(status["CapEff"],16))
            group = (path / "cgroup").read_text().splitlines()[0]
            part = group.split("/")
            unit = part[2] if (group.startswith("0::/system.slice/") and
                               UNIT.fullmatch(part[2])) else None
            data = dict(line.split(":", 1) for line in (path / "io").read_text().splitlines())
            if int((path / "stat").read_bytes().rsplit(b")", 1)[1].split()[19]) != start:
                stats["skipped"] += 1
                continue
            writers[(int(path.name), start, uid, caps, name, unit)] = int(data["write_bytes"])
        except (OSError, KeyError, IndexError, ValueError):
            stats["skipped"] += 1
    stats.update(visible=len(writers), units=len(units))
    return units, writers, stats


def report(previous, current):
    unit_delta = delta(previous[0], current[0])
    by_name = {k[0]: v for k, v in unit_delta.items()}
    tasks = []
    for (pid, start, uid, caps, name, unit), size in delta(previous[1], current[1]).items():
        tasks.append(dict(pid=pid, start_ticks=start, uid=uid, effective_caps=caps,
                          comm=name, unit=unit, all_devices_bytes=size,
                          unit_sd_bytes=by_name.get(unit)))
    tasks.sort(key=lambda t: t["all_devices_bytes"], reverse=True)
    return dict(coverage=current[2],
                services=sorted(by_name.items(), key=lambda item: -item[1])[:10],
                privileged=[t for t in tasks if t["uid"] == 0 or t["effective_caps"]][:8],
                other=[t for t in tasks if t["uid"] != 0 and not t["effective_caps"]][:5])


def main():
    if socket.gethostname() != "gway-001" or os.geteuid() != 0:
        raise SystemExit("restricted to gway-001 system service")
    os.umask(0o077)
    device = Path("/sys/block/mmcblk0/dev").read_text().strip()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    rows = deque(maxlen=151)
    prev = None
    next_scan = next_log = last_log = 0
    while True:
        now = time.monotonic()
        row = dict(epoch=int(time.time()), tick=now)
        try:
            row.update(vmstat())
        except (OSError, ValueError):
            row["vm_unavailable"] = True
        if now >= next_scan:
            try:
                current = scan(device)
                if prev is not None:
                    row["writers"] = report(prev, current)
                    row["elapsed_ms"] = round((now-last_scan)*1000)
                prev, last_scan = current, now
            except (OSError, ValueError):
                prev = None
                row["scan_unavailable"] = True
            next_scan = now + 10
        rows.append(row)
        while rows[0]["tick"] < now-300:
            rows.popleft()
        if now >= next_log:
            envelope = dict(boot=boot, device=device, page_bytes=os.sysconf("SC_PAGE_SIZE"))
            tmp = ROOT / ".new"
            tmp.write_text(json.dumps(dict(envelope, rows=list(rows)), separators=(",", ":")))
            tmp.replace(ROOT / "window.json")
            # Keep the peak pending pages and largest SD contributors each minute.
            recent = [r for r in rows if r["tick"] > last_log] if next_log else [row]
            peak = max(recent, key=lambda r: (r.get("nr_dirty") or 0)+(r.get("nr_writeback") or 0))
            scans = [r for r in recent if "writers" in r]
            top = max(scans, key=lambda r: sum(v for _,v in r["writers"]["services"]), default=None)
            print(json.dumps(dict(envelope, epoch=row["epoch"],
                  pending_peak={k:v for k,v in peak.items() if k!="writers"}, busiest=top),
                  separators=(",", ":")), flush=True)
            last_log = now
            next_log = now + 60
        time.sleep(max(.1, 2-(time.monotonic()-now)))


if __name__ == "__main__":
    main()
