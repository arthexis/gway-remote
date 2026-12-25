# Local deployment status snapshot

Remote owns the observation. After a genuine local deep status report (including
an explicit status request or deployment observation), the normal status path
best-effort publishes a projection in `/run/user/<uid>/gway-remote-local-status.json`.
The directory must be private, owner-matched and backed by tmpfs. There is no
persistent fallback; boot/logout clears the observation. No extra probes, timer,
or service are started by publication. Quick reports do not overwrite deep state.

The JSON schema `gway-remote/local-status-snapshot/v1` has four fields:

- `schema`: the schema identifier.
- `node`: short local hostname.
- `observed_at`: UTC-aware timestamp from the actual deep report.
- `components`: bounded list of `name`, `installation_state`
  (activated, staged, unavailable, unknown), and `runtime_state`
  (healthy, unhealthy, not_applicable, unknown).

No logs, paths or credentials are projected. Writes are atomic and owner-only;
publication failure never changes the authoritative status response. Consumers
must validate schema, node, states, timestamp and size, and treat older
observations as last-known/stale, not current health. An absent/malformed snapshot
is unknown. Reading the snapshot must never trigger a deep status refresh.
Fresh observations are produced by the existing explicit status/deployment
observation path; if none occurs, the LCD should show stale rather than invent
freshness. This is not used for admission or deployment authorization.

## Weighted Remote execution capacity

The same private tmpfs publisher writes a separate sibling
`gway-remote-capacity.json` so executor transitions cannot refresh deployment
timestamps. Only the canonical executor ledger is eligible. A committed
reservation, worker claim, launch failure, staged outcome or release publishes
a new aggregate. The existing LCD system-info timer calls Remote’s
`refresh_local_capacity()` in-process every 30 seconds after its priority and
backup checks. This hook opens only the canonical existing ledger using
SQLite mode=ro with zero busy timeout. A maintenance admission gate, missing
schema or read failure prevents renewal. No deep status, reconciliation,
migration, subprocess, renderer polling or persistent cache is required.

Example for schema `gway-remote/execution-capacity/v1`

```json
{"schema":"gway-remote/execution-capacity/v1","node":"gway-004",
 "observed_at":"2026-01-01T00:00:00+00:00","ttl_seconds":60,
 "capacity":8,"used":6,"profiles":{"default":1,"standard":1,"extended":1},
 "reserved":1,"cleanup_slots":0,"unknown_slots":0}
```

Profiles count executions, including queued reservations (`reserved` is a
subset). Auto has already resolved to the durable binding. Staged outcomes and
overdue unverified claims are excluded from profiles but remain charged in
cleanup_slots and unknown_slots respectively. Used equals the weighted sum
(1/2/3) plus both buckets. Terminal rows, including terminal unknown, release
capacity. No commands, identifiers, or AgentOps worker data are exported.

Consumers must share the executor UID, validate owner, node and age, and
discard counts at 60 seconds, even if a long job was previously
observed. Missing, unreadable or invalid data means unknown. A new boot
requires a real observation before displaying zero. This display has no role
in admission, authorization or cleanup.
