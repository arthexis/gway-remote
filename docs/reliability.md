# Watchtower reliability (#1146)

## Operator baseline

The enrolled operator can read reliability_14d via mcp_source_status.
This fixed aggregate omits reviewed events. An unavailable or slow ledger
omits the section and never blocks source discovery indefinitely.

Run `python3 -m gway_remote.reliability_report --days 14` from a matching
checkout as the ledger owner. This uses the existing read-only RequestLedger
connection. It needs no network access. The UTC cohort includes requests
created from start inclusive to end exclusive, grouped by current state.
Unknown and uncertain count as indeterminate. Active and cancelled requests
are separate from failures. Explicit capacity/admission and deadline records
take precedence over a generic failure. Failed commands and timeouts without
causal evidence cannot establish infrastructure failure. Probe receipt time
measures creation through last ledger update for successful hostname/id probes,
including polling delay. It is not end-to-end diagnostic latency.

Use `--events observations.jsonl` for additional evidence. Extract only the
JSON after the gateway journal prefix `gway_reliability ` for node_list and
node_capabilities latency (seconds from handler entry after authorization to
response assembly, including errors). Use one reviewed record per independent
operation per applicable category. Exclude application exits and confirmed
offline nodes from available_execution. Count a recovery only if the original
effect was reconciled without manual intervention. Use ordinary deployments
only and count unexpected intervention. Verify effects against owner receipts
before classifying retries. Missing observations mean unknown, never success.
Avoid duplicate samples across overlapping exports. No identifiers are needed.

Example input with illustrative timestamps and values

```jsonl
{"at":"2026-12-20T12:00:00Z","kind":"available_execution","success":true}
{"at":"2026-12-20T12:00:00Z","kind":"infrastructure_failure","actionable":true}
{"at":"2026-12-20T12:00:00Z","kind":"transient_failure","auto_recovered":false}
{"at":"2026-12-20T12:00:00Z","kind":"deployment","intervention":false}
{"at":"2026-12-20T12:00:00Z","kind":"retry","duplicate_effect":false}
{"at":"2026-12-20T12:00:00Z","kind":"diagnostic","seconds":1.25}
```

Compare counts, denominators and nearest-rank percentiles with #1146.
A null rate or percentile means no sample. Ledger totals exclude attempts
rejected before reservation. Reviewed rates describe the supplied cohort only.

## Interpreting node_capabilities

The additive readiness object distinguishes caller scope, enrollment identity,
reachability observation, gateway eligibility, admission gate and pinned probe
evidence. Inventory observations older than 900 seconds, future timestamps and
missing evidence yield unknown connectivity. Probe history covers the newest
8192 safe requests and 8192 periodic receipts within 900 seconds. Only matching
host pins qualify. A recent probe pass cannot guarantee a successful dispatch.
Gateway policy lists optional profiles only. Free slots, live provider health
and negotiated resources require independent observations and remain unknown.
Admission reflects the gateway gate only. No probe, SSH or reservation runs.

## Recovery

For tool errors, uncertain receipts and admission rejections inspect
result._meta["gway/recovery"]. Existing error text,
OAuth challenge and deployment codes remain available. Null dispatched means
delivery is unresolved. Never replay on that basis. Use node_exec_diagnostic
for the original request ID or node_deploy_status for the original deployment.
Scope denials concern the current call only. No automatic retries are performed.

## Recover an interrupted execution (#1146 P1.2)

Keep the original request ID. Call node_exec_diagnostic with the same owner.
Its receipt stays local and read-only. When the ledger has a matching owner,
result._meta["gway/reconciliation"] describes the current state. A historical
failure stage can outlive a successful result. Prefer the ledger state.

| Phase | Interpretation and next step |
| --- | --- |
| not_dispatched | Reserved at observation time. The original call may still claim it. Observe the same ID. |
| delivery_unconfirmed | Dispatch started or its reply was lost. Use node_result with the same ID. |
| delivery_confirmed | Worker acknowledged delivery. Poll node_result for completion. |
| terminal | Use node_result for retained output. The ledger preserves status if the worker cannot supply output. |
| terminal_unknown | The worker could not prove the final outcome. Review external evidence before any further action. |

An absent diagnostic is inconclusive. Do not generate a replacement ID.
Reconciliation happens on a result read and never submits or cancels work.
A verified queued or running receipt repairs an interrupted dispatch claim.
Stale acknowledgements cannot undo it. No background polling or output cache
is added.

## Automatic profile selection (#1146 P2.1)

To run asynchronously, set `profile` to `auto` and supply both positive integer
minima. For example, a test run needing 180 seconds and 256 MiB can use
`{"profile":"auto","min_runtime_seconds":180,"min_memory_mib":256}`
alongside the usual node, command and unique request ID.

| Effective profile | Runtime | Memory | Slots |
| --- | ---: | ---: | ---: |
| Ordinary (v1) | 60 s | 128 MiB | 1 |
| standard | 300 s | 512 MiB | 2 |
| extended | 900 s | 1024 MiB | 3 |

Both minima must fit. Ordinary requests retain the v1 receipt without a
profile field. Larger requests use the first matching profile advertised by
both the gateway and the receiver. A standard workload can select extended
if standard is absent from either policy. The selected profile must pass
the existing slot, memory, protocol and dispatch checks. A malformed reply,
insufficient resources or a busy worker never triggers another submission.
No command text is analyzed. Auto is asynchronous even for ordinary jobs.
Read results with the original ID. Repeating an identical request uses its
stored binding without fresh negotiation.

Omit the profile and minima to keep ordinary inline behavior. To require
exactly standard or extended, specify that profile alone. Existing operator
opt-ins and receiver enforcement requirements still apply. The capability
advertisement is not a measurement of the launched cgroup (tracked in #1124).
