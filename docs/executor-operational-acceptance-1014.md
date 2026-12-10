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
Both sealed, manifest-verified releases must declare capability 2. Otherwise
the legacy gate remains. Only confirmed terminal bindings with matching
budget and closed dispatch authorization are accepted; active, uncertain,
unknown, orphaned and inconsistent records block. No receipt deletion,
replay or force-thaw. Establish a compatible rollback baseline before
production activation. Node downgrade and abandoned-claim recovery remain
review gates; fixture transitions are not privileged acceptance.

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
