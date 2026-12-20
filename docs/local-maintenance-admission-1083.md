# #1083 — local maintenance admission, source-only increment

The existing node executor SQLite `job_admission_gate` already fences
new executor inserts through a trigger and typed deployment admissions through
`mcp_deployment_broker._admission`. Reuse it; do not create a second database,
new capability or cross-host freeze.

`Jobs.try_freeze_idle_for_maintenance(token)` claims that exact gate within
BEGIN IMMEDIATE only if there is no existing owner, queued/running/unknown
job, pending cleanup or unknown compacted receipt. Even a repeated token
cannot claim an existing gate. No cancellation, expiry, forced release, job
mutation or new CLI is introduced. Existing exact-owner thaw semantics remain
unchanged. The new method is intentionally not exposed to MCP or an operational
entrypoint.

## Remaining incompatible-work coverage before live adoption

The existing typed broker writes an accepted receipt under the same gate,
but a broker operation may already be accepted, running or uncertain when
the gate is acquired. Executor ledger idleness alone is therefore not a
node-wide reservation. Existing deployment drain code may reconcile pending
receipts and treats certain uncertain states as terminal; it is not a
read-only proof of backup quiescence. A maintenance owner must establish
broker receipt/lock/cgroup evidence, incompatible legacy/manual installer
coverage, protected operator work and relevant owner leases. If critical
evidence for the selected incompatible scope is unknown, defer. Compatible
application writers may continue under an independently verified resource
snapshot or replay contract. A crash with an
owned gate requires explicit exact-owner reconciliation, never automatic
thaw. Ordinary compatible release updates must not acquire this gate.

GWay Box #3 owns offline recovery, GWay Remote owns online operations.
Do not wire the candidate to a production backup or add new permissions.
No deploy, merge, node access or activation in this PR. Tests are disposable
SQLite fixture tests and verify the existing broker admission path.

The candidate also adds `maintenance_broker_idle`, an observation under the exact owned existing gate. It checks existing provider/request locks and requires terminal, cleanup-verified receipts, with no pending cleanup. It does not invoke the existing receipt reconciler, create a lock or automatically thaw. This is conservative: missing broker state or unverified legacy receipts block. It remains a partial proof, not the full producer boundary, and is not wired to a live caller.

## Managed scope evidence and explicit gaps

`maintenance_scope_status` rechecks ledger idleness under the owned gate, existing systemd/cgroup drain evidence, typed broker lock/receipt evidence and legacy dispatcher scan. It reports the limited Remote scope and never admits backup. Direct installer `deploy.sh` has independent staging/deployment locks and can run with a different UID than the selected executor (see `node_exec_identity.py`); a ledger read from the wrong account must not grant admission. Conflicting external local work and repository leases must use the relevant existing owner boundary; raw unrelated writes are not a global admission criterion. Do not copy private reservation code or change UID permissions. Charging/customer writers cannot be considered quiescent on the basis of process status; require a source-owned application consistency boundary with no customer impact, or defer. Unknown states remain blockers. The existing maintenance gate is the only candidate for managed Remote admission; no new coordinator is introduced. This draft does not change the runtime or grant a backup caller authority.

The isolated NetworkManager lab also now binds its post-DHCP source checks to the actual lease, rather than assuming the static fallback address is the leased address. The existing route and OCPP exchange assertions remain mandatory; no runtime network-policy change.

## Direct root package installer boundary

The archive installer now factors its existing root-owned .package-install.lock into package_installation_lock. Both the original installer entrypoint and a future maintenance supervisor must use the same inode; the latter must specify existing_only=True, already be the lock owner, and hold it before the executor gate (never while a ledger write transaction is open). Missing, linked, foreign or busy locks fail closed. No chmod, new namespace or permission is introduced. Tests cover contention in both directions and original inode retention. The helper is not called by a production backup runner. Root-side supervision and recovery after loss of the package-lock descriptor still need independent acceptance, especially pre-gate staging writes after a crash. Other owner installers and pruning paths, external work and OCPP customer activity remain uncovered. Do not treat the managed scope or this lock alone as global authority.

## CI registry isolation (#1088)

The two Debian labs use a temporary empty DOCKER_CONFIG, pull only official docker.io/library/debian images and run the acquired repository digest with --pull=never. No registry credential, permission, alternate image or validation change. CI 49898493122 demonstrated successful acquisition and the real SSH checks for Debian 12/13. The NetworkManager fixture then exposed that a DHCP profile may carry both a direct static address and a lease; select the DHCP default route's source and preserve the configured direct address assertion. The actual route, ping, OCPP and WireGuard assertions remain required.

## Operator entrypoint coverage

All ordinary, stage-only and Watchtower paths through deploy.sh now hold the same preexisting ~/.local/state/gway-remote/deploy.lock from before Ansible to receipt publication. Compatible updates do not acquire an executor freeze. A disposable shell fixture proves that a held lock blocks all three invocation forms before Ansible effects. This covers the shell entrypoint only, not arbitrary direct Ansible invocations or other UIDs. The root package lock, operator lock and executor gate must remain independently held by their existing authorized owners; do not infer exclusion from reading a lockfile. No new permission or live supervisor is introduced. Other repositories' incompatible producers require owner-side reservation contracts; customer data requires native application consistency and bounded impact. No backup admission is enabled.

## Owner candidates

OCPP CSMS #417/#418 introduces a bounded WAL read-snapshot API for the evidence database. It preserves concurrent safety/StopTransaction writers and reports open-or-uncertain count without identifiers. It does not freeze sessions; the subsequent canonical deploy-lock capture proves the scoped active-schema handoff, not arbitrary cutovers. Do not treat data consistency as admission. AgentOps #226/#227 introduces held_dispatch_boundary using its existing submission and writer locks, terminal evidence and conservative lease rejection; background tasks and external writers are still explicitly uncovered. The source-only owner_scope_fixture adapter composes that context with the already-owned Remote gate and rechecks scope while held. Unit tests use a synthetic module, not AgentOps execution. Actual owner package integration and approved provenance, lock ordering and same-UID validation remain unproven. No production caller, new permissions or backup admission.

The #227 candidate now holds existing background registry, worker and task record locks as well as dispatch and cooperating workspace writer locks. The Remote fixture adapter requires the expanded held-owner proof. Pending/uncertain tasks, orphan writer records and historical launched tasks lacking independent cleanup evidence defer. Uninstrumented shell writers, detached descendants, other UIDs, direct Ansible and customer/schema handoff remain outside proof. The adapter still cannot admit a backup; no operational entrypoint is added.

## Explicit exclusion boundary

The existing owner locks are advisory, not a system-wide mandatory write fence. A disposable regression demonstrates that raw writes outside participating entrypoints remain possible even while the Remote/owner scope is held. The adapter always reports external_writer_exclusion_verified=false and backup_admitted=false; never promote an empty process scan, PID absence, lock state, or a snapshot digest to proof of external exclusion. Owner SQLite WAL consistency and committed Git objects are scoped data guarantees, not a live filesystem exclusion. The approved Box #3 P1/P2 design requires enforced coverage only of conflicting work on selected protected resources and independently verified resource capture/restore contracts. Arbitrary unrelated writers may continue; absence of a global fence is not a blocking acceptance criterion. Unknown critical evidence for conflicting work, mutable files that cannot be captured stably, or unproved coupled restore invariants still defer the selected generation. No production runner or additional authority or permission is created. The composed schema fixture now stages privately and only publishes the disposable target after a fresh gate recheck; a failed recheck leaves no target. No production last-good receipt.


## Canonical owner and lock-order composition (#226 P2.3)

The source-only owner fixture now derives the executor account from the
existing root-managed identity selection, checks its real and effective UID
against the passwd account, and derives the exact ledger and AgentOps
dispatch/background roots and broker directory. No caller-supplied UID,
alternate HOME, unrelated idle ledger, symlink root or foreign/private
substitute can supply evidence. AgentOps independently checks the same
canonical passwd home and its own installed state constants. The proof
binds actual root and lock device/inode identities and all original held
owner descriptors, including the existing mailbox when present. The
fixture rejects the older boolean-only owner proof. A live witness is
only valid within its originating context; recheck the canonical identities,
the exact already-owned Remote gate and the held owner descriptors again
immediately before publishing a disposable candidate. Replaced roots or
locks, released gates and expired context proofs defer rather than publishing.

The ordering is outer-to-inner: the existing operator deployment lock
(if relevant) is retained by its operator; the existing root package lock
(if relevant) is retained by root **before** the executor gate. Remote's
durable executor gate must already be owned without holding a ledger
transaction across the owner context. AgentOps then takes its existing
submission gate, known repository locks, autonomous producer locks and
mailbox transaction, followed by background registry, worker and task
record locks. Existing acquisitions are nonblocking. Only then may the
source fixture take CSMS's existing schema handoff lock. Release in
reverse order; the Remote token remains owned and only its owner can
explicitly thaw. The owner fixture never claims either operator or root
lock is held; it does not grant or impersonate either identity. No new
reservation or lock namespace is introduced.

CI pins the exact public AgentOps revision. The offline fixture uses
disposable canonical directories and simulated identity *configuration*
with the actual unprivileged test UID; real SQLite admission and file
locks prove composition, failed rechecks and no publication on owner
inode replacement. This is source integration, not an installed-node
acceptance or a live backup runner. Actual per-node owner selection,
installed provenance, root/operator supervision, and any other
incompatible resource producer evidence require separately authorized
operational acceptance. Arbitrary unrelated writers remain outside the
contract; backup admission and production last-good remain false.

## Operational-readiness corrections (P1.1/P1.2)

The managed gway-001 backend wrapper now obtains the original operator
deployment/prune lock **before** token lookup, transactional backup or
effects. The parent shell retains fd 9 through the actual installer,
authenticated Mobile API verification, receipt/rollback, installed CLI
health and isolated MCP convergence. The nested installer receives that
descriptor; it independently verifies the named canonical inode, UID,
mode and link count and flocks the same open description, not an
environment-only assertion. Direct/stage-only deployments still acquire
the same lock. A busy lock rejects the outer operation before any
restart, backup write or rollback; genuine post-effect failures still
rollback while held. Watchtower's existing supervised transfer retains
its distinct release/reacquire lifecycle; the 001 wrapper will not enter
that handoff. No new operator or executor lock namespace is introduced.

The exact offline fixture pins merged CSMS #418 at
`3792887cd3461a1842a5ccf6f2309f77908739e6` and the accepted AgentOps #227
parent `1d62a6ce0be4bddb894de94578ac20151ef39712`. The CSMS owner now
returns canonical_schema_handoff_verified=true but explicitly
active_schema_handoff_verified=false and
noncooperating_cutover_excluded=false. Remote requires that narrower
proof, standalone verification and consistent owner receipt; it does
not infer exclusion of direct/noncooperating cutover. The disposable
adapter checks the actual private capture database and .capture.json
against the owner reconciliation API, then publishes the receipt intent
first and file last without clobbering either target, under the existing
CSMS-style private destination-directory flock. Recheck the held Remote
and owner scopes immediately before publication; a stale observation,
collision, or uncertain owner capture cannot publish an accepted pair.
A failure before database publication removes only this operation's own
unpublished intent; a failure after database publication preserves the
pair and reports explicit uncertain publication. This is source-only
fixture evidence, not production capture, restore, permission or
admission; Box's live runner stays disabled.
