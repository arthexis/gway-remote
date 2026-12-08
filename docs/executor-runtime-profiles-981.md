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
an exclusive-admission rule; preserving one slot for ordinary jobs does not
guarantee periodic probe scheduling under continuous load.

Profile starts are always asynchronous, even when the old inline-wait
argument is supplied. Capability, submit, result and cancel use individual
15-second SSH RPC budgets; the signed bridge retains its separate 45-second
start and 20-second result/cancel budgets. These are not an absolute
end-to-end HTTP latency guarantee: local ledger work and upstream proxies
also have deadlines. No RPC is stretched to 300 or 900 seconds.
The reservation's 120-second dispatch expiry is independent of job duration.
The node persists the actual execution budget; unit cap is budget + 10s,
cleanup grace 2s, stale margin +30s, frozen-ledger administrative drain cap
budget +40s. Production defaults and authorization remain unchanged.

Do not use the legacy archive installer for rollback. The gate-aware
package activation and explicit recovery procedure in
`executor-package-activation-981.md` remain required. Full real-duration
soak acceptance, deployment/operator rollback acceptance, fairness and
end-to-end transport deadline validation are separate from this prototype.
