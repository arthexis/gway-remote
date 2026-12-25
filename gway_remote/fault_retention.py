"""Opt-in fault recorder for gway-001. Never changes journal/watchdog policy."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import sqlite3
import subprocess
import tempfile
import time

NODE = "gway-001"
DAYS = 90
MAX_RECORDS = 20_000
MAX_BYTES = 64 * 1024 * 1024
MAX_MESSAGE_BYTES = 1024
HARDWARE = re.compile(
    r"(?:\b(?:mmc\w*|usb|ext4-fs|I/O|watchdog|under.?voltage)\b.{0,120}"
    r"\b(?:error|failed|failure|timeout|reset|over.current|detected|expired|panic)\b"
    r"|\bI/O error\b|\bEXT4-fs error\b|\bunder.?voltage detected\b"
    r"|\bwatchdog.{0,50}\b(?:did not stop|hard lockup|soft lockup)\b)", re.I)
MONITOR = "gway-power-monitor.service"
SYSTEM_OBSERVER = "gway-storage-observer.service"
METRICS = {"write_mean_us": 1_000_000, "read_mean_us": 1_000_000,
           "io_mean_us": 1_000_000, "gap_ms": 4500}
FIELDS = ("MESSAGE,_TRANSPORT,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT,"
          "SYSLOG_IDENTIFIER,PRIORITY,_BOOT_ID")
STOP = False


@dataclass(frozen=True)
class Fault:
    key: str
    epoch_us: int
    boot: str
    unit: str
    kind: str
    detail: str


def bounded(s, limit):
    return s.encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


def digest(*fields):
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def positive_int(value):
    return type(value) is int and value >= 0


def classify(entry):
    """Trust journal metadata, not the apparent origin in free-form MESSAGE."""
    if not isinstance(entry, dict):
        return []
    boot, cursor, message = (entry.get("_BOOT_ID"), entry.get("__CURSOR"), entry.get("MESSAGE"))
    if not all(isinstance(x, str) and x for x in (boot, cursor, message)):
        return []
    if not re.fullmatch(r"[0-9a-f]{32}", boot):
        return []
    try:
        ts = int(entry["__REALTIME_TIMESTAMP"])
        priority = int(entry.get("PRIORITY", 7))
    except (KeyError, TypeError, ValueError):
        return []
    if ts <= 0:
        return []
    unit = entry.get("_SYSTEMD_USER_UNIT") or entry.get("_SYSTEMD_UNIT") or entry.get("SYSLOG_IDENTIFIER") or "unknown"
    unit = bounded(unit if isinstance(unit, str) else "unknown", 160)
    def event(kind, detail, identity=cursor, t=ts):
        return Fault(digest(boot, kind, identity), t, boot, unit, kind,
                     bounded(detail, MAX_MESSAGE_BYTES))
    if unit == MONITOR and entry.get("_SYSTEMD_USER_UNIT") == MONITOR:
        try:
            data = json.loads(message)
        except ValueError:
            data = {}
        if isinstance(data, dict):
            fault = data.get("monitor_fault")
            if isinstance(fault, dict) and fault:
                return [event("power-monitor", json.dumps(fault, sort_keys=True))]
            report = data.get("storage_io")
            if isinstance(report, dict):
                peaks = report.get("peaks", {})
                found = []
                for key, limit in METRICS.items():
                    peak = peaks.get(key) if isinstance(peaks, dict) else None
                    if not isinstance(peak, dict):
                        continue
                    value, epoch = peak.get("value"), peak.get("epoch")
                    if positive_int(value) and value >= limit and positive_int(epoch) and epoch > 0:
                        # A rolling five-minute peak repeats across journal lines.
                        if abs(ts - epoch * 1_000_000) <= 360 * 1_000_000:
                            found.append(event("storage:" + key, json.dumps({"value":value,"epoch":epoch}),
                                               str(epoch), epoch * 1_000_000))
                return found
            reasons = {}
            for key, limit in METRICS.items():
                v = data.get(key)
                if positive_int(v) and v >= limit:
                    reasons[key] = v
            wd = data.get("watchdog_s")
            if positive_int(wd) and wd <= 6:
                reasons["watchdog_s"] = wd
            flags = data.get("flags")
            if positive_int(flags) and flags & 0xf:
                reasons["flags"] = flags & 0xf
            if data.get("uv") == 1:
                reasons["uv"] = 1
            if reasons:
                return [event("power-monitor", json.dumps(reasons, sort_keys=True))]
    if entry.get("_SYSTEMD_UNIT") == SYSTEM_OBSERVER:
        try:
            data = json.loads(message)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("storage_observer_fault"), dict) and data["storage_observer_fault"]:
            return [event("storage-observer", message)]
    if entry.get("_TRANSPORT") == "kernel" and HARDWARE.search(message):
        return [event("hardware", message)]
    if 0 <= priority <= 3:
        return [event("error", message)]
    return []


class Store:
    """One transaction per fault batch; nothing on ordinary or duplicate input."""
    def __init__(self, path, limit=MAX_RECORDS):
        self.limit = limit
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA busy_timeout=3000")
        self.db.execute("PRAGMA max_page_count=%d" % (MAX_BYTES // self.db.execute("PRAGMA page_size").fetchone()[0]))
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS faults (key TEXT PRIMARY KEY, epoch_us INTEGER NOT NULL, boot TEXT NOT NULL, unit TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS fault_time ON faults(epoch_us,key)")
            self.db.execute("CREATE TABLE IF NOT EXISTS capacity (id INTEGER PRIMARY KEY CHECK(id=1), dropped INTEGER NOT NULL, cutoff_us INTEGER NOT NULL, cutoff_key TEXT NOT NULL)")
    def close(self):
        self.db.close()
    def write(self, faults=(), now=None):
        cutoff = int(((time.time() if now is None else now) - DAYS * 86400) * 1_000_000)
        with self.db:
            cap = self.db.execute("SELECT dropped,cutoff_us,cutoff_key FROM capacity WHERE id=1").fetchone() or (0,0,"")
            for f in faults:
                if f.epoch_us < cutoff or (f.epoch_us, f.key) <= (cap[1],cap[2]):
                    continue
                self.db.execute("INSERT OR IGNORE INTO faults VALUES(?,?,?,?,?,?)",
                                (f.key,f.epoch_us,f.boot,f.unit,f.kind,f.detail))
            self.db.execute("DELETE FROM faults WHERE epoch_us < ?", (cutoff,))
            excess = self.db.execute("SELECT count(*) FROM faults").fetchone()[0] - self.limit
            if excess > 0:
                end = self.db.execute("SELECT epoch_us,key FROM faults ORDER BY epoch_us,key LIMIT 1 OFFSET ?", (excess-1,)).fetchone()
                self.db.execute("DELETE FROM faults WHERE (epoch_us,key) <= (?,?)", end)
                self.db.execute("INSERT INTO capacity VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET dropped=excluded.dropped,cutoff_us=excluded.cutoff_us,cutoff_key=excluded.cutoff_key",
                                (cap[0]+excess,*end))



FAULT_SUMMARY_PATH = Path("/run/gway-fault-retention/summary.json")
FAULT_WINDOW_SECONDS = 900
FAULT_SUMMARY_INTERVAL = 60


def publish_fault_summary(store, *, path=FAULT_SUMMARY_PATH, now=None):
    """Publish only a bounded count from the existing recorder.

    The service's systemd RuntimeDirectory owns this path. Never publish the
    private unit, detail, cursor, identity or raw journal records.
    """
    now = time.time() if now is None else now
    cutoff = int((now - FAULT_WINDOW_SECONDS) * 1_000_000)
    count = store.db.execute(
        "SELECT count(*) FROM faults WHERE epoch_us >= ? AND epoch_us <= ?",
        (cutoff, int(now * 1_000_000))).fetchone()[0]
    data = {"schema": "gway-remote/fault-summary/v1", "node": NODE,
            "observed_at_epoch": int(now), "window_seconds": FAULT_WINDOW_SECONDS,
            "fault_count": count}
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                dir=path.parent, prefix=".summary-", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(data, stream, separators=(",", ":"))
            stream.write("\\n")
            os.fchmod(stream.fileno(), 0o644)
        os.replace(temp, path)
        return True
    except OSError:
        return False
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def stop_handler(*_args):
    global STOP
    STOP = True


def run(store):
    """Follow the current boot, replay on restart; old accepted events deduplicate."""
    proc = subprocess.Popen(["/usr/bin/journalctl", "--boot", "--no-pager",
                             "--output=json", "--output-fields="+FIELDS, "--lines=all", "--follow"],
                            stdout=subprocess.PIPE)
    fd = proc.stdout.fileno()
    pending, buffer = [], b""
    due, prune = time.monotonic()+1, time.monotonic()
    summary_due = time.monotonic()+1
    try:
        while not STOP:
            if select.select([fd], [], [], .5)[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise RuntimeError("journal follower exited")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n",1)
                    try:
                        pending.extend(classify(json.loads(line)))
                    except (ValueError, UnicodeError):
                        continue
                    if len(pending) >= 512:
                        store.write(pending)
                        pending.clear()
                if len(buffer) > 128*1024:
                    raise RuntimeError("unexpected oversized journal record")
            now = time.monotonic()
            if now >= due or now >= prune:
                if pending or now >= prune:
                    store.write(pending)
                    pending.clear()
                if now >= prune:
                    prune = now + 3600
                due = now + 1
            if now >= summary_due:
                try:
                    publish_fault_summary(store)
                except sqlite3.Error:
                    pass  # The optional projection must not disrupt retention.
                summary_due = now + FAULT_SUMMARY_INTERVAL
    finally:
        if pending:
            store.write(pending)
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    if socket.gethostname().split(".")[0] != NODE:
        raise SystemExit("not the opted-in node")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    store = Store(Path("/var/lib/gway-fault-retention/faults.sqlite3"))
    try:
        run(store)
    finally:
        store.close()


if __name__ == "__main__":
    main()
