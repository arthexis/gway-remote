# Remote reservation retirement (#1262)

## Architecture and acceptance for #1262

Remote transports authorized operations and reports the observed result.
It does not decide application consistency, inspect private provider models,
grant ownership or serialize unrelated publications. Each application owns
its receipts, publication, rollback, recovery and resource transactions.
A shared lock, reservation, lease or equivalent global approval is obsolete.
Keep authentication, authorization, capacity limits, resource identity,
consistent capture, service recovery and media integrity checks.

* A provider schema change behind the same interface needs no Remote change.
  Transport success alone cannot certify capture. Poll by the returned
  identity. If correlation is lost, report unknown without resubmitting.
* Cut over dispatch on install, upgrade and requested same-SHA reinstall.
  Discard pending requests and dispatch history. Rollback must not resurrect
  them. A deliberate authorized resend after the cut is new. Test immediate
  dispatch without tombstones, independent inventory or manual reconciliation.
* Exercise independent publications concurrently and interrupt publication
  and rollback. Check native receipts and keep unrelated resources available.
  Exercise manual and scheduled backup, reject incomplete or changing evidence,
  and verify restoration and destination checks. An unsupported provider is a
  rollout blocker, never permission to certify an inconsistent backup.

These criteria supersede contrary legacy descriptions. They specify the
target architecture, not an assertion of rollout readiness.

### Appliance publication

AgentOps and LCD publish their own native release evidence. Remote records
each invocation and its return separately per component. A missing return
is uncertain. Drain older publishers before switching readers and writers
together. Legacy aggregate receipts cannot represent concurrent publications.
The shared backend and system workflows below remain migration work.

## Historical deployment blocker for Box 9943f81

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
* Score, webOS and the simulator use their native installer transactions.
  The inactive Box timer publisher takes a lock specific to that runtime
  during final validation, installation and file verification. All four
  workflows keep health and revision gates and have independent queues.
  Drain old workflow runs before upgrading. The timer lock cannot undo
  partial Ansible changes. An interrupted install requires exact file
  verification before activation.
* The backend, stage-mcp-runtime, HTTPS cutover and gateway routing paths
  still share mutable gateway resources. Keep the exact descriptor contract
  until all writers of the same configuration and service migrate together.
* Legacy Watchtower exchange accepts independent invocation identities for
  the same issue. The old issue index is dropped transactionally. Quota
  probes and external repository writers retain their resource checks.
  Do not roll back to an exclusive index with overlapping active rows.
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
drop-in. Gateway reconciliation owns loading that configuration. Stage and reader
publication use a nonblocking transaction on the operator's private
Odoo reader directory through validation and compensation. A second
writer fails before changing the reader. Verification is independent. Opt-in also serializes with
gateway writers because prepare and upgrade publish service overrides
and reconcile restarts the gateway. Stage only needs the reader. The publisher checks the actual inode and target
before compensation and verifies the restored reader. Changed or missing
published configuration requires operator reconciliation.

The five verify phases only count exact journal markers for a single active
gateway invocation. They can run during publication. A receipt describes
recent route use within that invocation, never acceptance of a candidate
release, installation health or authority to roll back.

### Clean AgentOps dispatch cut

Box #145 invokes AgentOps #266 on an empty, private offline
dispatch destination. Use initialize for a clean cut. Omit the old queue,
delayed deliveries, scheduled requests and per-request history. Do not
import an inventory. AgentOps records only the cutoff and accepts a new
authorized submission with a later timestamp for the same issue.
Quiesce old producers and isolate their inputs first. In particular, a
future-dated message cannot be classified by timestamp alone.

This path needs no independent submission history or manual reconciliation.
The separate archive protocol only applies to retained dispatch data.
Initializing a destination does not erase a running source, revoke external
effects or authorize installation. Preserve enrollment, quota, trust and
ordinary in-session retry protections. Remote does not read the cutoff,
select dispatch identities or decide whether an AgentOps request is new.
The Remote executor's job receipts protect retries of its own live request
IDs. They do not represent AgentOps issue reservations. A fresh dispatch
does not require restoring a previous AgentOps queue or its per-issue records.

### Broker publication and cleanup

Deployments of separate checkouts can run together. Each application has
its own pending receipt and publication transaction. The existing brief
executor admission transaction checks overlapping checkout paths before
writing the binding. No installer runs inside that transaction. Only
kernel cleanup evidence allows publication of a final result. Package
drain checks every pending receipt, including the legacy single receipt.
Drain old workers and pending effects before either upgrade or rollback.
Older readers cannot see the new per-application pending receipts.

LCD and CSMS workflow calls use their existing appliance queues. Receiver
installation runs per satellite. Gateway changes use the gateway's existing local publication transaction
through verification and compensation. No GitHub Actions group spans
gateway consumers. Contention can reject a writer. A failed remote
response is not proof of rollback. Inspect the effective configuration
before explicitly requesting another change.

The AgentOps HTTPS cutover runs inspections, preflight and read-only
verification outside gateway publication. Each still checks the approved
runner, revision, health and phase evidence. The verify-enable step changes
worker activation and therefore remains a writer. A read during a change
can fail and must never trigger a retry of the mutation.

HTTPS verification filters gateway journal evidence by systemd invocation
and rejects a process change during the check. A denied filtered query
fails verification. Never fall back to another invocation's evidence.

### Quota recovery

AgentOps verifies local authorization, demand, account, cooldown, cleanup
and resume evidence. Watchtower does not grant, release or schedule probes.
An older destination that expects central grants needs its own upgrade.
Each installation enforces its local reader limit independently. Concurrent
reads on separate installations using the same account remain possible.
