# Arthexis external task observation relay (#1092)

Paired with arthexis/arthexis#814 and #815. The public refresh command
accepts only the Arthexis execution ID and explicit ABB node. Existing
OAuth read and execute admission must resolve the same principal. The
Arthexis read plan checks the current owner association, current wait,
repository binding, cadence and tail. Watchtower independently resolves
the exact gway-001 AgentOps read-only task_status declaration and calls
it once via pinned SSH (existing 15 second SSH timeout). No submit,
cancel, retry, credential or delegated authorization is introduced.

The gateway forwards bounded evidence through the existing owner-bound
execute relay, never through public receipt arguments. The consumer
rechecks the owner epoch, identity, freshness and tail before appending.
A single in-process refresh is admitted at a time; timeout records
unreachable without retry; denial, malformed or mismatched replies fail
closed. The source read remains read-only; the ledger append is correctly
execute-classified. The previous complete catalog versions remain valid.

This is a one-shot relay, not an autonomous worker. The Feed's current
AgentOps event contract does not carry full task-status evidence or an
application-authorized triggering identity. Do not install another timer,
reuse a ChatGPT bearer or issue a service credential. Automatic delivery
requires a separately verified existing event and owner admission path.
Keep both changes staged until paired CI and approved ordinary activation.


## Private lifecycle hint contract

An existing authorized lifecycle may pass a bounded Arthexis hint containing
only `execution_id` and `expected_tail` to `refresh_hint`. This is an
internal adapter, not an exposed MCP tool or new transport. It calls the
existing verifier for both scopes on the current credential, requires the
same stable principal, reuses the one-shot serialization lock, re-reads the
owner-bound due plan and checks its tail. Stale/terminal hints perform no
AgentOps read or ledger append; live races remain fenced by the consumer.
Never persist the bearer, infer admission from a public root/owner
association, accept a supplied receipt, or reuse a machine feed credential.

Arthexis's existing outbox and minute repository collector are scheduling
and hint sources, not evidence of this dual admission. This source increment
does not install a subscriber, timer, service or new credential. A verified
existing authorized autonomous delivery context is still needed before
connecting either trigger. Preserve the one-shot public operation and
historical receipts; do not deploy these changes as autonomous acceptance.


## Approved existing machine collector policy

The owner authorized a narrow alternative to interactive OAuth: the existing
gway-001 arthe collector service reads the exact due plan from ABB over its
already pinned SSH/OS trust route. GWay's local `collector_receipt` function
checks hostname and non-root service account, validates the closed plan
schema, discovers the existing root-managed AgentOps provider registration,
and uses the existing bounded stdio adapter with live read-only declaration
validation for **only** task_status. The same normalization, identity and
response bounds are shared with the gateway relay; a timeout can record
unreachable, while denial/malformed responses fail closed. No generic tool
selection, OAuth credential, SSH key or new execution grant is introduced.

The existing ABB management-command service-user boundary authenticates
the machine via the established SSH/sudo route, pins the configured owner
epoch and association version, and appends using distinct
`collector-owned-agentops-v1` provenance and a local audit. It does not
impersonate an OAuth operator or assert that the read passed through
Watchtower. The owner ID/epoch alone are not credentials. Existing authorized
OS shell operators remain trusted, as in the catalog collector. Public
gateway observation refresh still requires verified dual scope; no public
MCP declaration changes. The existing collector's explicit disabled-by-default
opt-in and deployment must be reviewed separately. No new scheduler or
production activation is part of these PRs.
