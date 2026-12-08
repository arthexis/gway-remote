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
exact requested budget and at least two configured execution slots. Only then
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

The node serializes all admissions in SQLite. Experimental jobs cannot occupy
the last ordinary slot, and no more than one 900-second job can be queued or
running at once. Staged-but-not-cleaned jobs still count. A one-slot node
does not advertise experimental profiles. The existing periodic probe has
an exclusive-admission rule against ordinary jobs. When every active job is
a negotiated long-profile job, the fixed hostname probe may use the spare
slot. A probe never takes a long profile or starts during an ordinary job.
This prevents starvation caused solely by long-profile reservations, but
does not guarantee periodic probe scheduling under continuous ordinary load.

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
Expired-before-reservation starts are denied; after reservation but before
claim, the ID remains reserved and non-replayable; after a dispatch claim,
missing acknowledgement remains uncertain. No RPC is stretched to 300 or
900 seconds.
The reservation's 120-second dispatch expiry is independent of job duration.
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
three concurrent active readers; actual HTTPS profile testing needs an
independently authorized test deployment, not a production policy change.
