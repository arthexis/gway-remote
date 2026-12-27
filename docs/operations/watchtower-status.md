# Watchtower resources

Call MCP `watchtower_status` with an empty object and an existing
`gway:read` credential. On the Watchtower host itself, the existing
root-only CLI supports `gway-remote watchtower resources` and
`gway-remote watchtower resources --json`. The CLI observes the local
machine only. Enrollment status remains a separate command.
There is no node selector, command, service selector or remote transport.

Schema 1 reports host kernel observations, not per-service cgroup limits.
Discard samples older than max_age_seconds (10) from observed_at UTC.
Collection takes at most 1.5 seconds of caller wait, with one in-flight
worker per gateway process. Busy, stale or oversized samples return
unavailable. Metric gaps are explicit under unavailable. A partial sample
is usable. State ok describes collection, not service health.

Logical CPU count and one-minute load are not CPU percentages. RAM and
swap occupancy use bytes. Swap activity is cumulative pages since boot,
not a rate. Compare two samples only within the same boot. PSI reports
the 10-second average percentage of time with at least one stalled task.
Root and feed storage can share a filesystem. Never sum their capacities.
Queue and feed sizes are file lengths, not pending job counts. Missing WALs
are unavailable, not inferred zeros. No SQLite connection or journal read.
Gateway and link report systemd ActiveState only, not end-to-end readiness.
The fixed systemctl query has a 600 ms timeout. No persistent samples,
background polling, permissions, node registration or control actions.
