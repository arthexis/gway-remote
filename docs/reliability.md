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

The gateway mirrors gway/recovery and gway/reconciliation in a second JSON
text block for connectors that omit MCP metadata. The first content block
retains the original receipt or error. Authentication challenges stay private
to the standard MCP metadata channel.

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

## Batch inspection (#1146 P2.3)

Call `node_inspect` with `{"nodes":["gway-001","gway-005"],"sections":["health","disk","memory"]}`.
Omit sections for all eight. Up to three distinct nodes run concurrently, one
batch per gateway process. This operation requires execute scope. Live sections
use one fixed nonprivileged Python command per node through normal execution
authorization, signed bridge when configured, resource limits and receipts.
Only enrolled, eligible nodes can execute it. A deployment-only lookup reads
the caller's own ledger locally.

| Section | Returned evidence |
| --- | --- |
| health | Uptime seconds and one-minute load average |
| disk | Root filesystem total and free bytes |
| memory | Total and available RAM in bytes |
| services | Up to 16 failed system service names |
| network | Up to 16 interface names and operational states, without addresses |
| revisions | OCPP CSMS, OCPP Reports and AgentOps current release links visible to the executor |
| logs | Up to 32 visible error-or-higher journal entries counted over 15 minutes, no messages |
| deployment | State and update time of the caller's last updated deployment record on that node |

An empty revision map indicates no recognized release links. Journal visibility
depends on the executor account. Zero visible errors cannot prove a clean system.
Missing evidence is null. Results preserve input order. For pending work, call
node_result with the returned ID. Never repeat an uncertain dispatch just to
recover output. A busy response means the batch was not started.

## Resuming output (#1146 P2.4)

Keep the request ID before submitting. Use wait_seconds=0 to return after
dispatch. For ordinary inline calls Watchtower also stops starting result
reads when the remaining budget cannot accommodate a full result RPC.
Negotiated profiles retain their asynchronous start contract.

1. Call node_result with the same ID and integer cursor 0.
2. Append stdout once. While queued or running, save progress.resume_cursor
   as the next integer byte offset, including when the legacy cursor is null.
   An unchanged offset means no new complete text is available. Do not
   calculate offsets from the length of decoded text.
3. Check progress.available_bytes and progress.cancel_requested. Cancellation
   is an intent until the worker publishes a terminal status. After node_cancel
   keep polling node_result for the final outcome.
4. At a terminal status, read any remaining pages using the legacy cursor
   converted to an integer. A null terminal cursor ends the stream. Respect
   truncated and result_available. If a poll fails, keep the last consumed
   offset and repeat the read only. Never resubmit to recover a stream.

Updated workers checkpoint the existing bounded output buffer in the job
database. The first snapshot is eligible after one second. The minimum
interval grows by one second per 64 KiB retained. Busy storage may defer
snapshots. Programs that buffer their own output may remain silent.
A prefix proves neither successful completion nor process cleanup. Managed
terminal publication still requires cleanup evidence. Older workers without
progress support should be polled for the final result from offset zero.

## Compare a client catalog (#1146 P4.1)

An empty mcp_catalog_inspect request retains its existing response. Pass the
complete list of unprefixed client names in client_tools (up to 512 unique
names). Omit that field for a schema-only check. An empty list means the
client sees zero tools. schema_tools accepts up to 16 unique names.

For example, send `{"schema_tools":["node_exec","node_inspect","node_result"]}`.
Compare input_schema_sha256 with the corresponding raw tools/list inputSchema
using Python `hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()`.
Missing schemas return null. Unlisted names contribute only to a count.
This compares exact declarations including descriptions and array order.
A generated client signature can omit constraints. Check its fields and enums
separately if it lacks raw JSON. These hashes do not identify provider versions.

client_comparison reports missing live names (first 32 sorted, plus total)
and a count of names only the client reported. Check mcp_source_status for
partial discovery, scope and release changes before diagnosing a mismatch.
Refresh the connection, repeat tools/list under the same identity and compare
again. A mismatch alone cannot prove caching. If it persists, record the
revision, time, counts and affected public names. Never resend a pending
operation to refresh discovery.

## Snapshot doctor (#1146 P4.2)

Add `"doctor":true` to node_list (fleet), node_capabilities (one node) or
node_inspect (one to three nodes, include the services section). The original
response stays available alongside doctor.nodes. Read tools stay read-only.
node_inspect still requires execute scope and runs the selected fixed probes
once. Doctor itself issues no new request and never repairs, retries or grants.

For the same report locally, send the decoded JSON object from the first MCP
text block to `gway-remote doctor --from-stdin --json` (maximum 256 KiB and
256 rows). Omit --json for compact text. Exit 0 means no attention requested
for that snapshot, 1 means attention or missing evidence, 2 means invalid
input. Saved input is historical and untrusted. Confirm request ownership
before looking up a handle. Plain doctor and node doctor retain their local
drift and enrollment checks.

- A verified probe describes past execution. Check node_capabilities for current
  scope and admission. Capacity remains unknown until negotiation.
- inspect_connectivity means check link and observation age first. Do not reset
  registration on that evidence. A closed gate requires maintenance review.
- inspect_service_status means inspect the reported units on that node. The
  failed-unit list is capped at 16. An empty list cannot prove a particular
  service is installed, running or healthy.
- node_result means look up the original request_id. Never replay an uncertain
  operation. Missing service data stays unknown.

## Registration checks (#1146 P4.3)

On Watchtower, use `gway-remote register status NODE` to choose the next
inspection. The compact table includes NEXT CHECK. Filtered status with
`--json` adds next_action, execution_hold, operation_unresolved and
bootstrap_incomplete. Unfiltered `register status --json`, history and --all
keep their session format. No registration command is exposed through MCP.

| Next check | Operator action |
| --- | --- |
| review_reset_plan | Inspect `register reset NODE --dry-run` and the pending reset receipt. Require separate authorization before any change. |
| review_execution_hold / review_identity | Review the owner decision or identity conflict. Preserve holds and pins. |
| reconcile_enrollment | Review the original operation and peer state before issuing anything else. |
| inspect_completion | The selected invitation was consumed without recorded bootstrap completion. Check the existing stage receipts and profile. Do not replay the URL. |
| check_existing_session | Review the outstanding session in `register history NODE`. Do not publish the URL. |
| review_expiry / review_revocation / inspect_history | Inspect history and current authorization. Expiration alone cannot authorize renewal. A revoked or consumed link cannot be reused. |
| review_registration | Confirm the intended node and approved profile before issuance. |
| inspect_attestation / inspect_eligibility | Run `gway-remote node doctor NODE` and review the binding and eligibility separately. |
| inspect_connectivity | Inspect connectivity first. Unknown handshake evidence does not justify a reset. |
| verify_readiness | Check node_capabilities for current admission and recent probe evidence. Ledger eligibility alone cannot establish readiness. |

The table prioritizes one check. Review all flags before taking action.

## Provider versions and partial discovery (#1146 P4.4)

Read mcp_source_status and compare sources by (node, source). Each visible
source reports the following evidence from the current discovery call.

- registration_revision is the full lowercase Git SHA pinned in the node's
  provider registration. It is null if the declaration lacks a valid pin.
  It does not attest to running bytes or an upstream application's version.
- contract_sha256 fingerprints the visible canonical tool names mapped to
  [scope, inputSchema], using the same sorted-key encoding as catalog inspection.
  It includes execute contracts without publishing their arguments or tool lists.
  It excludes timing, revision, descriptions outside the input schema and
  legacy aliases. A missing fingerprint means evidence was unavailable.
- legacy_alias_count counts alias routes separately. withheld_contract_count
  counts canonical conflicts withheld from this catalog. Inspect node_discovery
  for declared versus available providers and timing. A missing provider,
  failed node or withheld conflict makes discovery partial. An intentional
  policy exclusion by itself does not.

A changed pin with a stable contract can be a compatible rollout. A changed
contract under a stable pin warrants checking the provider and refreshing the
client's tools/list. Treat partial discovery as incomplete evidence before
considering retirement. Neither digest nor pin authorizes a call. Every call
still uses fresh route checks and the owning node's declaration validation.

## Discovery latency (#820)

In a full batch of more than three providers, submit Odoo, OCPP, webOS
and Liturgia early if enabled. The three-worker ceiling, registry output
order and filtered requests are unchanged. This scheduling hint uses the
longer durations observed on 001. Other workloads can differ.

Inspect mcp_source_status.node_discovery for the following measurements.
On a single successful attempt with consistent new receiver timing, the
gateway reports provider_batch_ms (wall time including pool startup and
teardown) and outside_provider_batch_ms (remaining discovery time including
transport, receiver setup and validation). Individual provider durations
overlap. Never add them to approximate elapsed time. An older receiver,
a retry or inconsistent timing leaves the breakdown absent.

### Development measurement, Dec 22 2026 UTC

Five consecutive full discovery calls on 001 during rollout reported
2956, 4503, 6415, 3842 and 4526 ms, each with 12 providers and one attempt.
Use the same order of per-provider durations in a local three-worker
simulation, substituting sleep for each provider call and alternating
which policy runs first. Results in ms follow.

| Schedule | Five simulated batches | Median | Maximum |
| --- | --- | ---: | ---: |
| Registry | 1228, 1712, 3759, 1937, 2672 | 1937 | 3759 |
| Early start | 1069, 1658, 3405, 1924, 2655 | 1924 | 3405 |

This small simulation measures scheduling only. It excludes real subprocess
contention, SSH and host load. Repeat on the approved revision, distinguish
cold and warm observations where known, and compare provider batch time,
remaining time, timeouts and resource use before claiming the 3 s target.
