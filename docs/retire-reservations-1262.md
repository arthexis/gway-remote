# Remote reservation retirement (#1262)

## Deployment blocker

Do not activate this revision with Box 9943f81. Its installed manual and scheduled
dispatchers both enter recovery-coordinator.py through recovery-installed.py.
The dropped-privilege recovery-owner-bridge.py calls recovery-owner-reservation.py,
which opens jobs.sqlite3, takes the operator deploy lock, freezes the executor
and calls owner_scope_fixture. It would fail before capture with this revision.
No compatibility stub can truthfully return those ownership flags.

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
