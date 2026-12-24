# Experimental negotiated execution profiles (#981)

The ordinary `node_exec` path remains at 60 seconds. The new optional
`profile` argument accepts `standard` (300 seconds) or `extended` (900 seconds).
It is not a new OAuth scope or a new service. The existing execute scope,
current enrollment/pinned node check, request ownership and signed bridge
checks still apply.

## Disabled by default

No deployment task installs or enables the experimental policy. On both
Watchtower and the target node, the root-owned, non-group/world-writable
regular file `/etc/gway-remote/experimental-runtime-profiles.json` would have to
explicitly permit the same node/profile. Example **for an independently
authorized isolated acceptance environment only**:

```json
{"nodes":{"gway-001":["standard","extended"]}}
```

Missing policy means disabled; malformed, untrusted or symlinked policy fails
closed. ABB relay-only nodes are excluded. This is a node-level policy for
already authorized execute principals, not a grant to new principals.
Revoking policy blocks new profile admissions but does not prevent an existing
owner from polling or cancelling a previously accepted request.

## Negotiation and receipts

The gateway checks its policy, asks the pinned node for the separate
`runtime_profiles` operation, and requires correlated identity, version 2,
exact requested budget, weighted slot costs and enough configured slots for the profile. Only then
does it reserve the request ID, digest (including version/profile/budget),
and profile binding in the durable gateway ledger. The node rechecks its
own policy at `submit_profile` time. An unsupported version or wrong budget
does not fall back to `submit`.

The profile submit, result and cancel operations carry the persisted budget
and version. The gateway rejects acknowledgements or receipts with mismatched
identity, version or budget. SQL triggers fence legacy dispatch claims and
terminal writes to profiled gateway records, and legacy worker claims of
profiled node reservations. Repeating an already-bound request never
redispatches, including after a lost acknowledgement. A conclusive correlated
capacity/admission rejection is stored as a failed **admission**, without
pretending that a command result exists. Uncertain transport delivery stays
uncertain; no automatic retry or downgrade.

## Capacity and deadlines

The node serializes weighted admissions in SQLite. Automatic capacity is four
slots on hosts with at least four logical CPUs (fewer on smaller hosts). Default
jobs cost one slot, standard two, extended three. Two standard jobs can fill
the pool; extended plus default can also fill it. Existing root-controlled
capacity overrides remain valid. Staged-but-not-cleaned jobs still count;
profiles costing more than the configured pool are not advertised. The fixed periodic hostname probe may use a free slot beside ordinary
or profiled work on managed nodes; only one periodic probe can be active.
ABB retains its exclusive idle-only admission. A confirmed busy tick on
a managed node persists priority for the next five-minute slot: one spare
slot is protected from 95 seconds before its boundary until 60 seconds
after, or until admission of that slot's probe. No retry or preemption is
introduced; the timer's one-submit-per-slot contract remains unchanged.
On a single-slot node this can temporarily block new ordinary admissions.
Old node versions may ignore the priority marker but cannot exceed their
existing capacity cap. Missing cleanup evidence or a late/unavailable
timer can still prevent probe admission; the priority window expires.

Profile starts are always asynchronous, even when the old inline-wait
argument is supplied. Capability, submit, result and cancel use individual
15-second SSH RPC ceilings. The experimental start shares a 29-second
monotonic work deadline across negotiation and dispatch, propagated through
the pinned transport; a call never receives more than its remaining budget.
The signed bridge has a 32-second absolute connect/send/read deadline for
profile starts (legacy start stays 45s; result/cancel stay 20s). A trickled
reply cannot extend it. The checked Watchtower Nginx configuration for
`/mcp` has a 35-second upstream inactivity timeout. This margin is not an
absolute end-to-end HTTPS guarantee; proxy processing, SQLite lock waits
and receipt persistence can still outlast a client connection.
Expired-before-reservation starts are denied. A profile reservation persists
the original remaining dispatch window (at most 29 seconds), independently
of the job duration. Expiry while still reserved is an atomic terminal
admission failure, with reason dispatch_deadline_exhausted and
result_available=false. A result/cancel/duplicate can recover this receipt
after restart without a node call. Expiry and dispatch claim serialize in
the same SQLite write transaction; after a claim, uncertainty is preserved
and no replay is permitted. The legacy 120-second reservation expiry is
unchanged. No RPC is stretched to 300 or 900 seconds.
The node persists the actual execution budget; unit cap is budget + 10s,
cleanup grace 2s, stale margin +30s, frozen-ledger administrative drain cap
budget +40s. Production defaults and authorization remain unchanged.

Do not use the legacy archive installer for rollback. The gate-aware
package activation and explicit recovery procedure in
`executor-package-activation-981.md` remain required. Full real-duration
soak acceptance, deployment/operator rollback acceptance, fairness and
end-to-end transport deadline validation are separate from this prototype.

## Real-duration acceptance and performance

The opt-in foreground harness in `tests/core/test_node_exec_soak_981.py`
must run from an independently authorized operator session on an isolated
checkout, as the selected executor, **outside** any existing gway-exec job.
It rejects the installed remote job cgroup. Set `GWAY981_REAL_SOAK=1` and
`GWAY981_SOAK_PROFILE=standard` or `extended` for the explicitly authorized
foreground test. It uses only a unique temporary unit, a self-expiring sleep,
the actual candidate budget, and a disposable ledger; it does not activate
the MCP policy. Never detach it from a bounded remote worker or route around
its installed 60s cap. Failure retains the fixture ledger for reconciliation.
Real-duration acceptance is not yet complete.

The schema stamp optimization uses a transactionally published SQLite schema
cookie per ledger, with DDL invalidation. No job state or admission verdict
is cached. The existing fence/receipt triggers remain installed across
mixed versions. A fresh running result can return its initial valid
snapshot after a no-op cleanup attempt, avoiding an extra connection.
Benchmarks remain local, interleaved, with real transient short units and
three concurrent active readers. The instrumented benchmark distinguishes
connection/schema open, SQL body, and the worker's recorded claim timestamp
(the latter is a wall-clock estimate, not an internal startup trace).
The loopback HTTPS regression exercises real TLS certificate verification,
actual gateway and signed Unix bridge with synthetic authorization and node
transport. Live external HTTPS profile testing still needs independently
authorized isolated acceptance, not a production policy change.

## Negotiated memory (version 3)

New profile submissions negotiate both time and fixed memory budgets under
the existing independent gateway/node opt-ins. The public profile names and
execute authorization are unchanged. No caller-supplied memory override.

| Profile | Slots | Seconds | MemoryMax |
| --- | ---: | ---: | ---: |
| ordinary | 1 | 60 | 128 MiB |
| standard | 2 | 300 | 512 MiB |
| extended | 3 | 900 | 1024 MiB |

The capability response retains the v2 time map and adds a v3 memory map
and the target's aggregate capacity: half physical MemTotal, capped at 2 GiB.
Swap is not capacity. Missing/unreadable memory evidence denies larger
profiles. A new gateway refuses a v2-only node before reserving an ID.
The worker checks aggregate reserved memory inside the existing SQLite
admission transaction, including queued/running and staged cleanup rows,
with an ordinary-slot memory reserve when a profiled admission leaves a free
slot. Weighted slots and aggregate memory must both fit. The existing periodic
probe priority is preserved; ordinary-only jobs each cost one slot. The
capability advertises slot_capacity and profile_slot_costs; the gateway checks
both before reserving a new profiled request. Legacy receipt identities remain
unchanged.

Both ledgers preserve the exact immutable memory binding. New request
digests include version 3 and memory; historical v2 digests and receipt
fields remain unchanged, with the original 128 MiB binding. A v3 result,
cancel or acknowledgement must correlate version, runtime, memory, node and
request ID. A v2 request cannot be rebound to v3. Existing v2 receipts can
be read/cancelled after revocation without admitting new work. Migration
of terminal node history retains old and new memory bindings.

Deployment requires the existing coordinated drain/activation path on both
sides and verified effective cgroup limits, ordinary/probe headroom,
aggregate admission rejection, timeout cleanup and receipt recovery.
Do not treat CI fixtures as real installed-node acceptance.

## Admission diagnostic details (#1215)

An independently authenticated, correlated profiled rejection keeps the
legacy `capacity_or_admission` receipt reason and records a fixed
`admission_detail` (for example `weighted_slots_exhausted`,
`aggregate_memory_exhausted`, `periodic_probe_reserve`,
`maintenance_admission_closed`, `memory_controller_unavailable`, or
`history_capacity_exhausted`). The detail is returned on start, result,
cancel and owner-scoped diagnostic inspection. A legacy receiver's coarse
reason remains coarse; an unrecognized or uncorrelated reply is uncertain.

Pre-reservation capability negotiation separately reports a fixed reason
for absent opt-in, unavailable or invalid capability, insufficient
configured slot/memory capacity, or memory-controller delegation, where
the correlated capability proves that distinction. A blocked attempt is not
a command result; it does not claim that a separately racing request ID
could never have dispatched. The failure diagnostic records advisory
owner-scoped evidence and the existing request ownership/reconciliation
rules still govern. The MCP response mirrors fixed guidance in visible
text even when the connector does not render metadata. No diagnostic
changes admission, profile policy, job budgets, or retry authority.
