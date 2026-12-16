# #1083 — local maintenance admission, source-only increment

The existing node executor SQLite `job_admission_gate` already fences
new executor inserts through a trigger and typed deployment admissions through
`mcp_deployment_broker._admission`. Reuse it; do not create a second database,
new capability or cross-host freeze.

`Jobs.try_freeze_idle_for_maintenance(token)` claims that exact gate within
BEGIN IMMEDIATE only if there is no existing owner, queued/running/unknown
job, pending cleanup or unknown compacted receipt. Even a repeated token
cannot claim an existing gate. No cancellation, expiry, forced release, job
mutation or new CLI is introduced. Existing exact-owner thaw semantics remain
unchanged. The new method is intentionally not exposed to MCP or an operational
entrypoint.

## Remaining coverage before live adoption

The existing typed broker writes an accepted receipt under the same gate,
but a broker operation may already be accepted, running or uncertain when
the gate is acquired. Executor ledger idleness alone is therefore not a
node-wide reservation. Existing deployment drain code may reconcile pending
receipts and treats certain uncertain states as terminal; it is not a
read-only proof of backup quiescence. A maintenance owner must establish
broker receipt/lock/cgroup evidence, legacy/manual installer coverage, local
operator work, GWay Reserve consumers, OCPP customer activity and quiescence.
If any coverage is unknown, do not start backup effects. A crash with an
owned gate requires explicit exact-owner reconciliation, never automatic
thaw. Ordinary compatible release updates must not acquire this gate.

GWay Box #3 owns offline recovery, GWay Remote owns online operations.
Do not wire the candidate to a production backup or add new permissions.
No deploy, merge, node access or activation in this PR. Tests are disposable
SQLite fixture tests and verify the existing broker admission path.

The candidate also adds `maintenance_broker_idle`, an observation under the exact owned existing gate. It checks existing provider/request locks and requires terminal, cleanup-verified receipts, with no pending cleanup. It does not invoke the existing receipt reconciler, create a lock or automatically thaw. This is conservative: missing broker state or unverified legacy receipts block. It remains a partial proof, not the full producer boundary, and is not wired to a live caller.
