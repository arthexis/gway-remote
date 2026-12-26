# Remote reservation retirement (#1262)

## Deployment blocker

Do not activate this revision with Box 9943f81. Its installed manual and scheduled
dispatchers both enter recovery-coordinator.py through recovery-installed.py.
The dropped-privilege recovery-owner-bridge.py calls recovery-owner-reservation.py,
which opens jobs.sqlite3, takes the operator deploy lock, freezes the executor
and calls owner_scope_fixture. It would fail before capture with this revision.
Box writes active.json before calling the retired acquisition method. The
executor upgrade capability still reads 4. It cannot detect this API break.
An exception leaves that private intent in place even if no freeze occurred.
Do not install either side independently or automatically clear this evidence.
The timer installer also pins the exact adapter in its runtime closure.

## Runtime inventory

* Removed the private box-rehearsal-owner CLI and live rehearsal supervisor,
  writer inventory, release inspection and capture scope. The broker generation
  utility now independently checks the exact private ledger, schema and original
  request. It cannot migrate or recreate a ledger.
* Removed Jobs.try_freeze_idle_for_maintenance and maintenance_gate_idle, broker
  maintenance_broker_idle, update gate maintenance_scope_status,
  owner_scope_fixture and capture_owner_schema_fixture. No new gate or schema.
  Existing CI exercises historical client semantics only under tests/support/legacy_box
  with disposable Jobs. This does not certify a migrated installed Box.
* Watchtower OAuth, public read/execute policy, MCP source discovery and scope,
  gateway request deduplication, worker account, time, memory, capacity,
  cancellation and cleanup remain independent. No public MCP reservation endpoint
  for this backup path was found. Android release sequencing and network address
  reservations have distinct subjects. Go diagnostic models are offline tests.
* Operator installation locks, executor update freezes and broker request transitions
  protect publication, identity migration, delayed workers and rollback. A terminal
  unknown is evidence, not a running job. No historical rows, pending files,
  receipts, tombstones or locks are cleared. A pre-existing freeze has only a
  token, with no reliable purpose. Reconcile it under the old procedure before
  migration. Automatically clearing it could admit work during an actual upgrade.
* AgentOps dispatch/background guards, LCD Sound renderer and release journals,
  repository publication, Odoo migrations and Score rendering belong to their
  providers. Their private files no longer participate in Remote backup admission.
  Their ordinary deployment and application checks remain in force.

## Coordinated migration still required

Update both Box modes and separate restoration proofs before Remote activation.
Preserve selected-user identity, signed runtime manifests, group capture and
restore checks, package integrity, interruption evidence, resource limits and
media identity, mount, prior-generation and write checks. Exercise both modes
with disposable targets and concurrent publication, WAL changes, interrupted
capture and restoration. Native SQLite backup supplies one database snapshot.
Static checksums, Git seals and stable mutable-file checks do not supply a
simultaneous image of independent stores, nor prove a release was fully
published. For coupled resources require an existing provider transaction or
immutable generation and restore evidence. Defer the affected capture when
unavailable. Do not use a shared lock, provider file census or invented proof.

## Other paths requiring a separate migration decision

* The internal AgentOps coordination service is a second, real workflow
  authority. node_exec_protocol restricts snapshot/apply to the trusted relay.
  AgentOps coordination.py persists pending intents and awaits reserved state
  before launch. Remote agentops_coordination.py resolves repository and issue
  claims and separately manages account quota probes. This patch does not
  retire that exchange. Dropping responses strands clients. Faking grants
  loses replay and external-writer protection. Migrate launchers, terminal
  reconciliation and outstanding intents together, preserving authentication,
  quota budgets and durable invocation identity.
* canary_deploy.transaction and scripts/operator-deploy-lock.sh still share
  deploy.lock across broker and workflow installs (including Score and the
  Box timer). deployment_progress reports waiting_for_reservation. Removing
  this cross-application lock needs verified native protection of shared
  installation paths and rollback, including concurrent versions of the
  same installer. Preserve revision, power, temperature and watchdog checks.
* appliance_watch writes a per-target SHA before dispatch to handle an
  ambiguous GitHub response. This is a retry journal with no holder or lease.
  Worker active slots and Watchtower request budgets likewise track actual
  execution capacity. None is evidence that another application is busy.

## Decision boundaries and verified limits

Remote authenticates the caller, binds the node and request, validates the
public tool declaration, enforces read/execute and execution limits, and
returns the provider result. Transport success alone says nothing about
capture success. Application inventory, retention and snapshot selection
belong to the provider. Unknown or missing operation evidence must stay
unknown. The destination owner still decides whether writes are safe.

The provider contract regression runs two private layouts and a missing
publication through ProviderTransport, SSHTransport, serve_one and real MCP
stdio, with SSH looped back to a disposable node receiver. The fixture
publishes its own capture/status result. The same tool and registration work
with a flat item or a generation index. A missing item returns isError and
failed. Read scope cannot capture. The test removes the coordination backend
from the import path. Ordinary SSH now imports only envelope shapes, and
private relay validation and receipt forwarding no longer import the ledger.
Timeouts remain reviewed resource limits in mcp_provider_deadlines. The
adapter still pins the exact registered executable and verifies tool scope.

Appliance Report leaves the deployment queue. It uses one attempt snapshot
for status and diagnosis and only the matching sanitized log. Started work
without a terminal result is unknown. A published failure tail remains
available. If the release or activation timestamp changes during observation,
the report drops the associated health and activation evidence. This detects
observed movement, without promising an atomic cross-service snapshot.

### Native resources tested against Box 9943f81

* One SQLite backup includes committed WAL data and restores independently.
  In a disposable test two attached databases were committed together at
  epochs (1,1) and then (2,2). Calling snapshot-sqlite.py before the second
  commit for one and after for the other, followed by restore-sqlite.py,
  produced (1,2). Both passed integrity_check. No committed pair matched.
* remote-continuation includes remote-jobs, executor-jobs, deployment receipts
  and registration. Even a single immutable generation can predate a
  completed external effect. Equal captured and restored projections cannot
  prove safe restart. Reconcile the job identity against surviving effect
  evidence before replay, including after a consistent point-in-time restore.
  Preserve uncertain outcomes. Mail's ambiguous sends still need independent
  reconciliation. No automatic retry follows snapshot verification.
* The Git group seal detects changed selected trees and the base checks detect
  observed static or mutable drift. Per-tree checks cannot bind a later service
  activation to the same generation. Keep package closure and native quiescence,
  separate restoration evidence, media matching and write-time verification.
* Before rollout test manual and scheduled installed dispatch, interruption
  on both sides of publication and rollback of the complete pinned pair.
  No compatible new Box pair has been validated. A rollback of one component
  alone is unproven.

### Remaining concrete consumers

* AgentOps 7f3f340 uses reserve_submission, reserve_admission, terminal
  reconciliation, distributed_leases, workspace_sessions and quota_probe.
  Missing configuration with an enrolled mailbox is refused. The authenticated
  explicit node-local path excludes managed suspension and scoped continuation.
  It cannot stand in for all launches. Preserve existing claim settlement for
  direct recovery, initial waits, federated receipts and quota resumption.
  New work needs provider-owned invocation deduplication and native workspace
  isolation before the central protocol can be retired. No synthetic grant.
* deploy_entrypoint and the Box timer validate descriptor 9 and its named
  inode. stage-mcp-runtime uses that exclusion through recovery and rollback.
  broker_history and broker_generation protect administrative transitions.
  Backend, appliance, Score, AgentOps cutover, timer, simulator, remote workloads,
  satellite runtime, Watchtower Odoo mutations, routing and webOS remain
  queued. Score and webOS have native installer locks, but the current Box
  adapter still assumes publications cannot cross its base capture. Verify
  generation pinning and rollback at each publisher before removing that
  shared dependency. Health and revision checks remain local safety controls.
* Legacy status probes, pinned executable paths, deployment aliases, public
  receipt schemas and opt-in notifications still use explicit mappings. Replacing
  a privileged executable or trust binding with provider-supplied data would
  change authorization. Prefer independently registered public status tools
  and immutable publication receipts when those interfaces become available.

### Offline recovery boundary for remote-continuation

Box selection at 9943f81 names two historical executor stores
(`gway-remote-exec-arthe` and `gway-exec`). Neither identifies the active
account conclusively. They are not a dispatcher and its downstream outbox.
Keep both, including tombstones. The deployment receipt hashes and registration
digest in the group profile do not bind every shell effect to an invocation.

Reproduce with `pytest tests/core/test_node_exec_robustness_981.py -k effect`.
The worker commits queued → running before spawning the shell and records
the result separately. A backup at queued can predate a successful append.
Running the restored job appends twice even if every member was captured at
one instant. The second test interrupts outcome recording. Reopening the
original ledger and simulating an inactive unit in unmanaged mode yields
unknown. Managed cleanup may require additional evidence and time. The
retained unknown suppresses
resubmission. Rolling back that ledger loses the protection. A transport ACK,
a missing receipt and equal round-trip hashes cannot settle this ambiguity.

For an offline archival fallback, use an independently verified stopped source
with dispatch, timers, executors and publishers inactive and no outstanding
units. Identify account and release from authoritative installation evidence.
Preserve both SQLite stores via standalone backups, registration, the complete
deployment receipt history and release bindings together in one immutable
archive. Verify integrity and digests against an independently retained
manifest after extraction into an isolated target with execution disabled.
Reject incomplete evidence. Keep that target offline. This is not a resumable
Box capture and cannot satisfy the live restoration gate.

For resumable operations the effect producer must durably bind invocation,
target and payload to the effect and result in its own transaction, retain
that evidence beyond the restore horizon and return the same outcome on
duplicate delivery. Query the surviving authority before any selected retry.
Keep completed receipts, hold conflicts and unknowns for reconciliation,
and admit pending work only through that same idempotent operation. Arbitrary
shell commands lack this contract. An executor-only journal cannot close
the crash window. Box must verify the provider result before publication.


### Watchtower Odoo publication boundary

The Odoo stage playbook owns the prepared release. The opt-in publisher
switches the reader symlink, restarts its service and publishes a gateway
drop-in. Gateway reconciliation owns loading that configuration. All three
mutations still serialize with gateway deployment. The existing queue is
needed because checking a symlink before rename is not an atomic comparison
against another writer. The publisher checks the actual inode and target
before compensation and verifies the restored reader. Changed or missing
published configuration requires operator reconciliation.

The five verify phases only count exact journal markers for a single active
gateway invocation. They can run during publication. A receipt describes
recent route use within that invocation, never acceptance of a candidate
release, installation health or authority to roll back.

### Offline dispatch pair and independent history

Box 683350ef2f9c929d2a431340bc66f85a29352dae tests the installed AgentOps
477e87f758f0292aa6ae8f49506a96e79b42e6c1 interface. Use the Box dispatch
adapter on isolated copies only. Preserve the earlier artifact and a separate
cutover artifact with independently authenticated digests and counts. Keep
the affected dispatch offline through reconciliation. Neither revision
makes Remote's legacy Box upgrade compatible.

A complete cutover inventory must account for every frozen issue reference
and UTC timestamp through the last accepted submission on every origin,
including scheduled, manual, local, federated and continuation requests.
Compare the surviving producers' exports against independently retained
caller receipts and scheduler records. Require destination evidence of any
ambiguous external effects. The coordinator sees opaque identities only for
coordinated requests. It cannot reconstruct all timestamps or account for
local dispatch. A second copy of the same backup cannot establish freshness.
No complete independent archive is established by these repositories.
Missing coverage, conflicting results or an empty v1 source leave affected
dispatch offline. Preserve unrelated applications' own recovery decisions.
