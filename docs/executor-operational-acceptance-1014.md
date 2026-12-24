# Operator acceptance (#1014)

Production stays at 60 seconds; this document does not authorize activation.
See #981 and executor-runtime-profiles-981.md.

## Discovery
At fad0e613 the installed gateway declares profile but the connected client
omits it. The authenticated loopback HTTPS regression verifies actual
tools/list with synthetic auth/transport. Obtain fresh discovery via the
supported client, with operator approval for reconnect. Record only schema,
protocol, scope and revision, never tokens. Require optional string enum
standard/extended, unchanged required fields and gway:execute scope.
Compare server and client schemas; report confirmed connector defects.
Do not bypass client validation.

## Transition
Both sealed, manifest-verified releases must support the selected ledger
contract. Time-only version 2 can advance to memory-aware version 3 with
the reviewed ordinary forward adoption (live compatibility epoch 1 to 2).
Use the node-local bounded drain and Watchtower primary execution fence only;
no auxiliary coordination freeze or separate manual transition flag.
A downgrade to a time-only gateway is refused; node capability 4 protects
retained enlarged memory bindings. Active, orphaned and inconsistent bindings
block. Reconcile dispatched profiles by original request ID before adoption.
Only the forward epoch 1 / ledger 2 to epoch 2 / ledger 3 primary gate may
retain an uncertain v2 claim unchanged when its original digest, profile and
128 MiB binding match, its dispatch flag is closed, and both its expiry and
last update exceed the full profile drain window. It is never re-dispatched
or treated as a terminal receipt. The strict rollback/legacy gates do not
accept this exception. Existing durable terminal unknown receipts
remain unknown, not successful or replayable. No receipt deletion,
replay or force-thaw. Establish a compatible rollback baseline before
production activation. Node archive installer capability 3 checks retained bindings under the
owned, drained fence before pointer changes and during recovery. It
requires both node selections to understand profile receipts when any
binding exists, including compacted tombstones. The v2 helper can prove
empty history under the existing identity fence; retained history needs
v3 inspection. Node terminal unknown with confirmed cleanup remains
unknown, not a confirmed gateway receipt. Inconsistent bindings block.
Use the updated installer, never an older installer to evade this check.

Abandoned gateway claim recovery uses the existing proven-generation
cutoff and per-request pinned transport. Profiled claims use result_profile
with exact persisted version, runtime and memory. No submit/cancel; unavailable, wrong
binding or unknown profile results remain uncertain. A full row comparison
under the SQLite writer lock preserves concurrent authoritative receipts;
the binding guard is opened only inside a correlated terminal transaction.
Legacy claims retain their original recovery behavior. This is fixture
acceptance, not privileged service acceptance.

## Operator-only soak
From an independently authorized foreground login as the selected non-root
executor on an approved managed test node, verify cgroup v2, trusted user
manager, capacity and isolated exact-SHA checkout outside /opt/gway-remote.
Never invoke from node_exec, detached children or AgentOps. No production
policy files. Run sequentially from the isolated checkout:

    GWAY981_REAL_SOAK=1 GWAY981_SOAK_PROFILE=standard python3 -m unittest discover -s tests/core -p test_node_exec_soak_981.py -v
    GWAY981_REAL_SOAK=1 GWAY981_SOAK_PROFILE=extended python3 -m unittest discover -s tests/core -p test_node_exec_soak_981.py -v

Record SHA, sanitized timing and fixture identifiers; require running past
65s, timed_out within harness budget window, stable receipt after reopen,
cleanup complete, rollback_ready and no surviving fixture descendants.
Retain failed fixtures for reconciliation. Short success/cancellation
for both profiles also require acceptance; current soak covers timeout.

## Isolated external HTTPS
Separately approve test gateway/node, distinct TLS hostname/trust, keys,
credentials, pinned enrollment, ports, private ledgers and isolated policy
files. Do not reuse production credentials or policy. Use supported MCP
initialize/tools/list and tools/call with explicit profile and fresh IDs;
poll/cancel as owner. Exercise both-sided policy, version/budget matching,
success, timeout, cancellation, lost ACK, expiry, wrong owner/scope/node,
missing/one-sided/invalid policy, one slot, relay-only node and restart.
Verify 29s dispatch work, 32s absolute signed bridge, 15s RPC and 35s proxy
inactivity separately from job runtime. No replay/downgrade. Verify normal
60s capacity, periodic probes, cleanup and isolated rollback. Record
sanitized receipts, SHA and latency distributions; confirm production
policies remain absent. External acceptance is distinct from loopback.
