# Canary power diagnostics

The opt-in user unit samples the Pi without opening a watchdog device, feeding the timer or changing its configuration. On the canary, install gway_remote/power_monitor.py as ~/.local/lib/gway-power-monitor/power_monitor.py (0600) and deploy/gway-power-monitor.service as ~/.config/systemd/user/gway-power-monitor.service. Use the same reviewed revision. Run systemctl --user daemon-reload and systemctl --user enable --now gway-power-monitor.service. To stop, use systemctl --user disable --now gway-power-monitor.service. Removing the runtime directory loses the in-memory evidence.

The private runtime directory under $XDG_RUNTIME_DIR/gway-power-monitor holds summary.json refreshed every two seconds and window.json refreshed every minute. The user journal records transitions and minute summaries. Samples can be lost if power fails before a write. No electrical current or rail voltage is inferred. Check the previous boot with journalctl --user -b -1 -u gway-power-monitor.service.

After both protocol endpoints are deployed, the existing Watchtower five-minute health timer reads one fresh summary from the eligible pinned gway-001 relay. Look for power_monitor in the gway-mcp-periodic-execution-health.service journal. A missing sample cannot mark a node healthy or unhealthy. A reset before the next poll can lose the last part of the window. No new credential or public operation is required.

The 300-second window uses maxima except for minimum available KiB and watchdog seconds remaining. Flags are the firmware bitwise union. USB1 through USB4 are cumulative kernel overcurrent event counts for the internal hub, not amperes. CPU and SD busy values use parts per thousand. SD io_mean_us is the largest interval mean of completed reads and writes, including time spent queued. gap_ms is sampler spacing. Missing sensors are null. missing counts incomplete core samples. boot is a shortened boot ID and rsts is raw reset evidence, not a diagnosis. The monitor reads CPU and memory every five seconds, temperature every ten and the remaining sensors every two.

## Storage diagnostics on 001

The existing user service also writes private io.json and window.json in
$XDG_RUNTIME_DIR/gway-power-monitor once per minute. The journal entry
storage_io retains the rolling five-minute report. Use boot and epoch to
correlate reports. Overlapping reports repeat observations, so deduplicate
MMC batches by their since and until timestamps. The numeric summary.json
contract for Watchtower and deploy admission stays unchanged.

* Each two-second mmcblk0 interval reports mean read and write completion
  time in microseconds including queue time. No completions means null.
  queue_milli is weighted I/O milliseconds per elapsed second, so 2000
  represents an average of two outstanding requests.
* CPU iowait, blocked tasks and PSI some/full deltas are host wide.
  Pressure fractions use parts per thousand. Missing PSI stays unavailable.
  A busy SD does not by itself prove system-wide pressure.
* Every ten seconds window.json lists up to five visible processes by
  combined read_bytes and write_bytes deltas. Use PID plus start ticks.
  The counters cover all storage, may include deferred writes and cannot
  attribute an individual request. Inaccessible, new and short-lived tasks
  may be absent. Check skipped, visible and truncated before drawing
  conclusions. Scans stop at 512 PIDs and use no additional privileges.
* Every 30 seconds the monitor reads up to 65 current-boot kernel lines,
  retaining only fault categories and times for mmc0, mmcblk0 and SDHCI.
  At most 64 lines are classified and eight matches listed per batch.
  count is null on command failure. Truncated batches are lower bounds.
  A message count does not measure unique hardware failures.

Keep process names local. Do not forward detailed records through the
numeric relay. The observer does not issue disk probes or change boot,
kernel, journal, service or watchdog settings.

## Optional system accounting for gway-001

The companion is separate from the user sampler. Install the reviewed
gway_remote/storage_observer.py as a root-owned regular file under
/usr/local/lib/gway-storage-observer/ and the matching
deploy/gway-storage-observer.service in /etc/systemd/system/. Use only
administrator-owned paths. Enable the service only on 001. Stop and disable
this unit to remove the observer without interrupting the user sampler.

The service samples global /proc/vmstat every two seconds. Multiply page
counts by page_bytes for bytes. nr_dirty is waiting for writeback and
nr_writeback is being written. nr_dirtied and nr_written are cumulative.
The private /run/gway-storage-observer/window.json contains five minutes
of observations refreshed once a minute. The service journal records the
minute's highest pending page sample and busiest system service interval.
Correlate by boot ID and epoch with storage_io from the user monitor.

Every ten seconds compare up to 768 PIDs and 384 system.slice entries.
The kernel's cgroup io.stat wbytes for the exact mmcblk0 device is a
service-level SD counter. PID write_bytes covers all devices. Matching
unit_sd_bytes is shared by processes of the same unit and must never be
summed across PIDs. Null indicates no matched positive delta. Root and
effective capability holders are separated from ordinary tasks.
Kernel writeback, exited tasks and children accounted on wait limit
attribution. Short-lived tasks can be visible only in the unit totals.
No command lines, file paths or environment values are collected.

The unit uses only the capabilities needed to inspect cross-UID /proc
counters. No direct device access, network, application hooks or
watchdog configuration are needed. No change to the relay schema.
