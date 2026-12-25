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
