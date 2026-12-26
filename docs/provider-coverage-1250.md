# Provider coverage before maintenance

This is a source-only checkpoint for #1250. Historical admission remains
unchanged. The collector lives in tests/support/provider_coverage.py.
No live adapter is registered. Do not run the fixture against a live node.

## What the current interfaces establish

The administrative registry authenticates the provider declaration. The
deployment revision describes the desired runner and can differ from the
installed provider revision. Neither a healthy component nor an installation
receipt attests to the absence of outstanding effects. A previous deployment
outcome can remain unknown. This checkpoint does not classify it.

The following contracts were reviewed at the declared entrypoints. Recheck
their versions and identities before any integration. No private receipts,
deployment paths or installation credentials are required for the tests.

| Owner | Existing exclusion or observation | Missing proof required for use |
| --- | --- | --- |
| AgentOps | release_state.locked, release activation and reconciliation, separate held_owner_boundary for dispatch and background writers | Bind release, pruning and build locks to an unchanged release generation. Observe build pending state, activation and rollback journals and unit transitions without invoking recovery. Preserve dispatch, background and lease proofs independently. |
| LCD/Sound | deployment_lock.open_lock(create=False), enclosing lock check, release_activation.verify_installation, activation journal and renderer restart marker | Under continuous exclusion verify the active generation, both pending markers, renderer service and pruning or direct installer coverage. A verification command alone cannot retain the lock. |
| Odoo | Installer holds deploy.lock and checks the installed revision | Attest database migration and rollback completion, service transitions, direct Ansible writers and a native database consistency boundary under the owner lock. |
| Repository provider | Broker runs an immutable build that stages and renames its release. The shell exit trap is best effort. | Provide a common existing lock for staging, publication, pruning and direct writers, plus a read-only inventory of interrupted builds and outstanding publication. No such complete interface was found in the declared runner. |
| Aeon Score | Upgrade takes admission and render locks and checks render job records | Hold both existing locks without creating them. Verify queue, renderer units, descendants and outstanding upgrades. Include this writer even without prior broker receipts. |

Every remaining registry entry, including a provider with no deployment
declaration, requires owner coverage or independently reviewed evidence of
disjoint scope. The fixture accepts no exclusions. Inventory external writers
and service-specific leases separately. Registry membership cannot prove
writer completeness.

## Evidence contract and limits

* Review the complete registry binding, owner identity, writer inventory and
  lock device/inode independently of the observation. Registration pins include
  installed revision, runner declaration, executable identity fields and user.
  They do not authenticate executable bytes. Production readers must be
  independently trusted code with authenticated owner identity and provenance.
* The fixture holds the exact executor gate, worker directory exclusion and
  distinct pre-existing writer locks in deterministic order. It checks the
  broker pending marker and rechecks the bindings around observations and at
  normal exit. Each trusted reader enumerates writers independently and binds
  a fresh challenge to its registration. A challenge alone is no signature.
* Each writer must explicitly report whether activation, rollback, cleanup,
  leases, detached writers, queued work or inconsistent source state remain.
  Missing fields, nulls, extra writers, errors and lost bindings refuse the
  sample. A sample cannot authorize a backup or replace the broker.
* Prior to live integration, prove continuous control of registry publication,
  legacy workers, direct installers, external writers, manager jobs and
  kernel cgroups across namespaces. Check boot, generation, lease expiry and
  loss of ownership through release. Validate the actual provider lock order
  and crash recovery. The fixture uses cooperating local flocks and cannot
  establish these properties for uninstrumented providers.

Offline regression command

    python3 -m pytest tests/core/test_broker_transition_fence.py

A passing run establishes the fixture contract only. Keep the existing broker
refusal in place until the real owner proofs are implemented and reviewed.

## Composition checkpoint after #1251

Only the tests under tests/support and tests/core implement this model.
There is no runtime registration, change to maintenance_broker_idle, cleanup,
permission or proposed deployment. A successful synthetic series leaves
all historical decisions unchanged. In particular, the regression with
27 terminal records lacking cleanup and one accepted record still refuses
admission and checks every original byte.

The fixture in tests/support/held_provider_set.py requires the existing
executor gate, takes the broker transition exclusion and a **synthetic**
registry publication lock, then enters native contexts in sorted owner order.
Each provider takes its own locks once in its own dependency order. The
review plan binds owner, registration, generation, each device/inode and
lock mode, independently of the list of writers returned by the reader.
The model checks Linux whole-file locks held by the fixture process. Missing,
duplicate or extra registrations and writers fail. Every effect needs an
explicit observation for each writer. A replay, deadline, lost gate, changed
boot or caught failure poisons the series. Exit checks run before reverse
unwind. No sample is reusable or authorizes any action.

Run the hermetic suite with

    python3 -m pytest tests/core/test_held_provider_set.py tests/core/test_broker_transition_fence.py

For an additional offline check, use an isolated non-root account with three
independently reviewed, pristine public source checkouts. Run from Remote
with absolute checkout paths in the order shown. This imports test code and
provider modules, so never use untrusted paths or an appliance.

    python3 -B -m tests.support.provider_checkout_smoke REPO LCD_SOUND AGENTOPS

The script verifies exact commits and cleanliness before imports. It uses
Repo #30 inventory, LCD/Sound #153 observation_lock and AgentOps #255's
disposable owner boundary plus the existing release lock. It checks real
kernel contention in temporary directories and requires rejection of the
partial interface. It does not exercise a real manager or release, run
installation, query databases or fetch code. Normal CI needs no other
checkout. Only the synthetic five-owner test supplies complete-shaped rows.

### Remaining evidence before a production design review

| Scope | Independent proof still required |
| --- | --- |
| Remote | Authenticate the whole registry and capture selection, including undeclared and external writers. Control publication, already running legacy workers, queued tasks and namespaces continuously. Authenticate boot, process start and generation, actual code and account, lease expiry and delegated lock ownership. |
| Repo | Verify operator and privileged Ansible callers use the supervisor. Bind active manifest, rollback, interrupted staging, external prune, workspace writers and surviving children. |
| LCD/Sound | Verify service protocol on supported managers, transitions and descendants, direct and privileged publishers, restart obligations, runtime writers and leases. A shared observation lock must never grant nested writer authority. |
| AgentOps | Retain independent dispatch, background and lease proof. Bind native release and unit observations, complete payload, build, prune, publication and durable activation/rollback settlement after crashes. |
| Aeon Score | Authenticate full release and rollback, banks, job ownership, uploads, receipts, upgrades, orphan units, cgroups and detached renderers under admission then render exclusion. |
| Odoo | Fence direct Ansible, privileged CLI publication, jobs and service transitions. Prove durable migration/rollback and native database and filestore consistency together where in scope. |

Kernel lock snapshots cannot detect every unlock/relock between samples.
The reviewed provider must retain the original descriptors without gaps.
A production verifier also needs a trusted outer timeout for stuck readers,
a complete dependency order, independent discovery of writers and proof of
state continuity through capture and release. No inventory of synthetic
writers, caller-supplied boot string or absence of activity proves those
properties. Unknown historical outcomes stay unknown.

### Box #144 scoped reservation (unregistered)

`box_capture_scope.reserve` belongs inside the existing authenticated owner
supervisor, after its exact Jobs freeze and before reading the first base byte.
It does not call thaw or install a broker exception. The caller retains package
and operator locks and must keep the reservation around all dependent groups,
restoration checks and final direct Git reads. A failure poisons the context.
The outer durable owner handles interruption. Never treat a released flock
as proof of cleanup.

Supply a locally verified Authority for the node, boot, selected UID, ledger,
provider registry, policy digest and exact per-run Box projection. Obtain
the baseline lock identities independently from the selected runtime. Bind
all direct writers and external publication paths, even where the registry
has no deployment declaration. The compatible read class must have no
effects. Native SQLite DML is compatible only for a reviewed, independent
standalone resource with no group coupling. Schema changes still need a
separate held lock. The existing Jobs gate remains conservative for work
submitted through that executor. The reservation adds no permission to run it.

The independent in-process witness must enumerate the current operation
inventory under these locks, return the fresh challenge, approved projection
digest, complete observed Writer tuple and all outstanding incompatible
effects. This includes queued work capable of crossing the boundary,
detached writers, incomplete publication, rollback and leases. A challenge
is freshness only. Never use a provider assertion or echo the expected list
in production. No live issuer or mapping is installed by this PR. Do not
nest a second acquisition of a provider lock. Shared-only or delegated
locks need their reviewed native adapter before use.

Run the disposable join with the Box tests directory at
af9b8ab4214066ec36ee43110b8db8c47a415bf5 on PYTHONPATH using
`python3 -B -m tests.support.box_capture_join`. This exercises the same
installed dispatch and candidate fixture in both modes. Registry, node,
writers and current-effect observations are simulated. Jobs, lock contention,
WAL capture and restored data are real temporary resources. Before adoption,
prove that the actual publisher and direct entrypoints cannot cross the
held boundary and an interrupted publish remains visible after process exit.
No media operation or replay of historical requests is part of that test.

### Native publisher validation

For Repo, LCD/Sound and AgentOps the reviewed writer identities must bind
the canonical installer lock for the selected account. LCD uses a shared
observer lock because an exclusive ancestor lock would itself authorize a
nested installer. Keep the independent effects witness, including direct
root writes, partially removed releases, untracked queues and managers.
A marker can veto capture. Its absence cannot establish coverage.

With reviewed checkouts of gway-repo #32 (666a844e), gway-lcd-sound #154
(e06dd720) and gway-agent-ops #258 (b0e23a17), put the absolute Repo src,
LCD scripts and AgentOps package root on PYTHONPATH. Run as a non-root user:

    python3 -B -m tests.support.box_native_writers

This invokes Remote broker.run, Repo's actual publication supervisor,
AgentOps prune and the LCD prune entrypoint under contention. A disposable
child exits with 71 inside the publication supervisor after release of the
reservation. The next reservation must reject its preserved intent.
The fixture redirects the account, registry and owner state. It does not
invoke privileged Ansible or establish live service or external writer coverage.

### Local-only rehearsal (uninstalled, no backup admission)

Review invocation for the root-owned source from this exact commit:

    /usr/bin/python3 -IBS /opt/gway-mcp/releases/<reviewed-merge>/gway_remote/box_rehearsal.py --review-sha256 <independently-approved-SHA256>

Verify the standalone script in the official immutable release before use. The reviewed Remote zipapp
must include the private socket child. It checks a root parent via SO_PEERCRED
and the existing executor account. Never invoke it as a Remote job. No shell,
remote tool, timer, new daemon, network, media or erase permission is involved.
The root side validates a private offline schema-3 template with Box #144,
not a live dispatch. It never installs or executes that policy.

The pin authenticates root-private /run/gway-box-rehearsal/review.json.
Only existing independently verified inputs are permitted:

* dispatch and policy pin dispatch.json and policy.json in that directory.
  supervisor pins this root-owned source file.
  remote pins /usr/local/bin/gway-remote. runtime and runtime_sha256 are
  the exact 34-file installed Box map and official compact manifest digest.
  node, uid, boot, selection, registry, ledger, broker, publication and
  writers bind the selected account and existing projection. Lock and
  ledger identities are [device,inode]. Each writer has operation, kind,
  resource, lock and identity. Include the canonical installation lock as
  installation / publish / @base. deadline_ns is a local monotonic expiry
  at most five minutes away. No evidence is reused after exit.
* admin binds an existing root-private path and identity for cooperating
  privileged writers. No creation or inferred adoption. inventory_path and
  inventory_sha256 pin an independent current root-protected inventory with
  node, boot, uid, registry, writers, system_units and effects matching the
  review. Read it again under exclusion at each challenge. Only include
  incompatible system units whose transitions are fenced. Require inactive,
  loaded, no queued job or control group. This is not a user-manager probe.
* effects partitions only incompatible operations exactly once into checkpoints
  with operations, roles, generation (SHA-256), high_water, intent and
  settled. Each index pin has path and sha256. Use the protected canonical
  projections described in AgentOps #258, including durable starts, manager
  jobs, leases, descendants and external rollback. Never populate these
  from the expected writer list, create an empty generation as a substitute,
  or treat a marker's absence as proof. Producer adoption and authenticated
  projection issuance are external prerequisites. Without them the rehearsal
  is unavailable. Root supervision cannot constrain an unrelated root writer.

Budget is 24 seconds for the handshake, 29 for the supervisor with cleanup
margin. Package installation, conflicting publication and new executor jobs
may defer. No service is stopped. On disconnect the executor unwinds locks
and thaws only its own token. No schema creation or migration. An unverified
result, hard kill, uninterruptible I/O or uncertain thaw requires owner
reconciliation before retry. Success reports released and backup_admitted
false. It proves neither physical boot nor permission to capture.

The optional isolated join uses the same Box #144 tests path and
`python3 -B -m tests.support.box_rehearsal_join`. It exercises both modes,
real package POSIX locks on four temporary files, the Box schema-3 review,
Jobs freeze and release over a socket pair and a changed policy under hold.
It substitutes the machine identity, component files, registry and independent
inventory. It makes no statement about the installed node.

### Synchronous release evidence under the same hold

`owner-release-v1` covers one existing publisher operation. The owner emits
its current registered revision and a digest of the live release state in
each private challenge. Root reads the protected manifest separately.
All three samples must agree within this rehearsal. No content comparison
is carried across backup attempts. No owner checkout or payload is run.

* Repo uses #32's durable writer intent, rejects staging or omitted release
  executables and binds the registered revision to the installed release.
* LCD/Sound uses the shared observer lock and its existing publication digest
  over the actual MCP tree. Activation, restart and prune markers veto the
  observation independently. Renderer and local installation transitions
  remain external to this MCP-only proof.
* AgentOps requires arthexis/gway-agent-ops#260. A mutation records a unique
  pending intent under the real writer lock. Only that writer can move its
  own intent to the last-return slot. The observer rechecks the named lock,
  rollback and current links, verified identities, release build evidence
  and the operation's postcondition. No return slot can clear a different
  failed attempt. Older installations without evidence stay unverified.

An effects entry of this type has exactly method, operations (one of
publisher:agentops, publisher:repo or publisher:lcd_sound) and external.
External identifies a different incompatible @base operation on a distinct
held lock with independently protected intent and settlement evidence.
Include direct_install, ansible and external_workspace roles, plus the
AgentOps roles from #258 or renderer, manager, prune, rollback and activation
for LCD. This does not enroll external writers, establish manager coverage
or resolve an unknown. Do not invent an empty index or a substitute lock.

Run `python3 -B -m tests.support.box_release_join` with absolute Repo src,
LCD scripts and AgentOps #260 package roots on PYTHONPATH. Temporary owner
state, a simulated registry and a private socket exercise the actual prune
writer, Repo stage, LCD content digest and the consumer. A child exits at
the runtime audit event for a prune removal. Rehearsal must reject the
preserved pending evidence after restart and release only its own freeze.

For AgentOps #260 the existing privileged Ansible playbook also enters a
directory flock before preparing a manifest write. A private, fsynced
intent spans the rest of the publication. Success moves only that intent
to the last-return slot after digest verification. Verified compensation
uses a different slot. An interrupted preparation remains unresolved.
The supervisor takes the shared registry lock after the owner locks,
checks for pending and rollback files and independently compares the
protected return record to the live manifest and registry inode. No
receipt is issued for an unchanged manifest. Do not synthesize evidence
for older installs. The disposable join substitutes the protected receipt
and registry identity. Hosted AgentOps CI separately exercises privileged
publication and rollback in its temporary registry.

### Resource-specific writer sampling

The previous traditional **live-source** trial passed disk verification
and internal boot ([Box #98](https://github.com/arthexis/gway-box/issues/98)).
It used a full copy with supplemental SQLite snapshots. Some stores had
only live file copies. The restored hook lacked its helper and the timer
had no next event. Retaining the old card offline after rotation describes
fallback custody. The source was running during capture.

Keep native SQLite (including WAL), stable sets with bounded reconciliation,
the Git round trip and independent candidate verification. A read or an
independent native SQLite transaction needs no deployment receipt. A schema
change, coupled group commit, package replacement or publication can split
a generation. These need continuous exclusion for that scope. Neither old
job outcomes nor a successful boot prove the next capture consistent.
The rehearsal takes the actual operator-deployment lock from
scripts/operator-deploy-lock.sh in addition to installation, package and
provider locks. It neither captures data nor changes services.

For a reviewed synchronous writer use one held-writer-v1 source with
operations and ordered entries. Each entry binds operation and binding
(the digest of the exact installed writer row), programs (path and sha256
of each authority-bearing executable or module), unit (null for a direct
writer, otherwise manager, service name and fragment_sha256), and outcome.
A single atomic_file must be below the approved stable-tree directory and
bind its binding_sha256. A publisher outcome names an independently sampled
owner-release-v1 publication. Actual file bytes and identity, the loaded
service fragment and live manager state are sampled under the same kernel
locks on entry, recheck and exit. No historical content pin is used.
Manager data alone cannot prevent a start. Only enroll a verified entrypoint
that takes that exact lock before any effect and holds it through return.
Unknown overrides, processes, cgroups, jobs or changed samples refuse.
Do not map detached work, multi-file writes, leases or missing settlement
to a single atomic replacement. The independent external index remains
required for unresolved external publisher effects. This code does not
supply missing node inventory or activate backup admission.

### Explicit queued generation revocation (local operator only)

    gway-remote broker-generation preview REQUEST_ID
    gway-remote broker-generation revoke REQUEST_ID --confirm-sha256 APPROVAL

Scope is one exact typed broker request. Preview binds the SHA-256 of
the complete original queued claim, node, boot, broker directory, operator
UID, revision and action. This is a per-claim generation, never a cutoff
by time or boot. The confirmation only revokes permission to start that
claim. Use outside a Remote job, under separately approved operator control.
No batch or force option. Do not issue a revocation on a deployment with
unreviewed launch paths or workers that can act without re-reading the
accepted claim under its original request lock.

Revocation holds the worker transition fence, operator, provider and exact
request flocks, plus the existing executor ledger admission transaction.
A worker that already claimed wins. An unclaimed delayed worker must read
the permanent uncertain claim after taking the request lock, including
the older per-request worker path. The claim and byte-exact original
commit together via fsynced atomic replacement. The private audit is
omitted from the updated status protocol. An interrupted call is
unconfirmed until preview. Never replay the old request or restore a
pre-revocation state directory over a live installation.

The recorded result stays unknown. No terminal, cleanup or settlement
attestation is issued. Existing terminal records are outside this
operation. The existing maintenance check must still refuse the uncertain
receipt. This operation is independent of resource observation. A revoked
claim is never a resource witness. The disposable join runs both Box modes
under the scoped locks, checks WAL recovery and verifies historical refusal
before and after. Runtime use still requires the actual covered writers
and independent settlement evidence. This PR does not switch the installed
backup gate.

### Continuous observations through candidate verification

The owner context held_observation uses the same scoped reservation and
private socket for each check. The supervisor rechecks protected evidence
on every fresh challenge until release (3 to 4096 challenges within the
original deadline). The installed rehearsal exercises three and exits
without opening a device. When Box already owns the deployment flock,
the same process can lend its descriptor. The guard checks the exact
reviewed inode, effective owner and kernel WRITE lock under the current
PID on entry, each recheck and exit. It never releases the caller's lock.
An unlocked descriptor, foreign lock or loss of continuity invalidates
the observation.

The disposable join uses the actual Box coordinator, the executor ledger,
the original deployment lock, a synthetic single publisher with separate
intent/settlement files, a private supervisor socket and a WAL database.
It substitutes the protected file reader and installed registry in the
fixture account. A superseded unknown and an unverified terminal are both
preserved, neither is eligible for archival. A held writer or unmatched
intent refuses before base construction. Both triggers verify a candidate
only for a settled, protected fixture. This does not authorize production
capture or attest external writers. Before field use the installer must
supply the independent writer inventory and current external settlement
source required by inventory() and effects(). A reviewer cannot derive
those from the selected paths, a quiet service or an empty journal.

### Appliance invocations under rehearsal

Remote's manual run, automatic AgentOps installation and scheduled/batch
installers acquire appliance.lock. For gway-agent-ops and gway-lcd-sound
they persist a unique pending intent before invoking the owner and replace
only that generation with a return after verification and durable installed
status. A crash or failed rollback cannot be settled by another deployment.

For appliance:agentops or appliance:lcd_sound bind the caller to the
operator-deployment lock and declare appliance-publication-v1 with the
single operation and receipt_sha256 (canonical digest of the returned
object and corresponding attempts.json entry in a two-element array).
The independently reviewed inventory must pin this pair. The observer
holds the additional appliance flock, verifies its inode and checks the
current owner release and privileged registration on every challenge.
There is no legacy marker backfill. AgentOps additionally needs its real
dispatch/requests/submission.lock as an @base mutate writer. Inspect raw
workspace-writers intents and lease directories under that gate. The
pinned CI installation exercises agent workspace-run before, during and
after exclusion, deploy.sh, ansible/publish-mcp.yml, and failed readback.

The pinned AgentOps workspace-run uses a private Linux subreaper. The
writer intent remains until the foreground process and adopted descendants
finish, including separate sessions without the original descriptor.
Unconfirmed cancellation, timeout or supervision failure retains the
intent. The offline join invokes the installed CLI and checks denial
during a detached write, followed by successful rehearsal after return.
This covers command descendants only. Jobs handed to another manager or
writers outside workspace-run still require their independent settlement
source. Never synthesize an empty index or infer coverage from inactivity.

### AgentOps report and dispatch gates

For selected agent-state owned by gway-agent-ops, bind both existing
dispatch/report.lock and dispatch/requests/submission.lock as mutate
writers with independently reviewed device/inode identities. Both are
relative to the selected account's .local/share/gway-agent-ops. The
gway-agent-report.service entrypoint (agent report --json) takes the
first before mutating its delivery cursor, queued records and receipts.
A competing run defers under that lock. The second excludes new workspace
writer admission. Neither the service's inactive state nor the timer's
enabled state is settlement. Keep all existing producer and lease checks.
The quota display refresh already attempts the operator and release locks
in shared mode. The reconcile tick updates the task ledger, so it still
requires verified SQLite or owner-contract coverage for the actual file.

### Privileged AgentOps publisher

The root playbook writes a one-transaction generation in .agentops-effects
under the provider registry. Before mutation it persists the complete
operation and intent. Only a verified reread can publish the matching
settled entry. A restored prior manifest has a separate rollback result.
The agentops owner-release-v1 source with appliance:agentops must supply
an ansible object with separately reviewed generation, intent and settled
SHA-256 values. A publication nonce selects exactly one immutable pair.
The root observer checks these against the actual registry, account, boot
of publication, pinned nonce, manifest and directory identity under flock.
The boot of the current rehearsal is checked separately. No matching files
can be issued for an installation predating the producer. Never backfill.
The pair covers only the playbook's manifest operation. Preserve the
independent external inventory for every other direct or delegated writer.

### Additional base writers

The private review and independent inventory must agree on local_publications.
Enroll reports for the diagnostic archive and publication tree, and catalog
for the repository catalog. Each entry has path and identity [device,inode].
The site with both intersections must include both. Never skip enrollment
because a timer is inactive. Verify the installed program versions and
effective directories before approving these bindings.

* Reports uses the existing /var/lib/ocpp-reports/diagnostics directory
  inode, owned by ocpp-reports. Require ocpp-reports #363 on the import
  CLI, HTTP handler and publication paths before relying on this lock.
  Refuse staged or previous publication trees. The base database discovery
  and native restore check remain required for index.sqlite3.
* Catalog uses the selected account's .local/state/arthexis-catalog/refresh.lock
  from sync-repository-catalog.py. Refuse a different effective XDG root
  or group-writable lock. The catalog's typed files retain their Box proofs.

These holds exclude concurrent transitions. They cannot certify a completed
rollback, a remote delivery or completeness of the publisher inventory.

### Local release sequences and independent enrollment

On Repo and AgentOps releases with the sequence writer, the private
owner-release-v1 mapping requires sequence keys generation, identity
(device and inode), tip (SHA-256 over exact bytes) and events (even count).
Both inventory and review must pin the same values. At each held challenge
the owner recomputes the chain and checks the current lock, resource,
caller identity, paired boot and intent/return, alongside the native
release and independent administrator readback. An interrupted writer,
replayed pin or changed file fails closed.

The first writer starts a fresh local sequence only. It does not authorize
an enrollment or make findings about earlier operations. Before enrollment
the independent supervisor must verify current release and rollback
targets, actual writer exclusion, outstanding manager work and unresolved
effects for the selected resource under the same locks. No historical
result is imported or changed. A synchronous return cannot stand in for
independent effect settlement. Preserve the independent external pins.

The live log is capped at 4 MiB or 8192 events. Rotation requires an
independently preserved, byte-identical checkpoint at
/var/lib/gway-box/release-checkpoints/<root-name>/<prefix-sha256> with
root-owned non-writable ancestors and root:installation-group 0440 file.
An authorized archive custodian must verify exclusive group membership,
ownership, full sequence and durable retention before sealing it.
No checkpoint is created by the writer or by rehearsal. No unpaired log
is compacted. The successor generation identifies its archived prefix.
Missing archive authority causes refusal at capacity, never eviction.

### Independent initial observation

Use only on the reviewed, installed root-owned supervisor outside the
executor. The operator pins a separate private review containing initial.
Invoke the same administrative entry point with --initialize-sha256
instead of --review-sha256. The ordinary rehearsal rejects initial inputs.
This command never installs a policy, authorizes I/O or writes a settlement
index. The supervisor issues a current observation on the third held
challenge. Only its expired digest is reported after successful teardown.

The independent root inventory and review must have identical initial
objects with contract held-current-v1, selection, policy, registry,
expires (the same monotonic deadline_ns), and bindings. For each native
publisher map each applicable role to a nonempty list of distinct real
held-writer-v1 operations. The external reference must be one of its
external_workspace operations. Pin actual programs and manager fragments,
not fabricated locks or marker files. The inventory reviewer must establish
that every mapped writer takes the named lock before its first mutation,
finishes all effects before releasing it, and has no unaccounted delegated
work. Never enroll unknown, independently detached or noncooperating
writers. Keep existing separate settlement evidence for other operations.
AgentOps and LCD require actual appliance receipts. AgentOps also requires
the privileged Ansible pair. Manager and renderer bindings require units.

The root parent checks its own live child's kernel lock set and namespace,
separately queries managers, checks the protected registrations, and binds
each fresh challenge to the reviewed producer sequences and native payloads.
A transient AgentOps unit or queued job in scope, unstable release, missing
role, writer proof, lock or digest invalidates the session. No result
is reusable for a later attempt. The hosted test uses real kernel locks,
user systemd, a staged Repo release and disposable role bindings. It does
not establish the appliance's inventory or represent a full Box deployment.

### Owner attestation for systemd writers

Box and the provider review the effective configuration and its effect on
writer exclusion. In the authenticated held-writer-v1 inventory, include
each approved drop-in in the existing `programs` pins (path and SHA-256)
alongside the writer executable. Supply their exact systemd order as
`unit.drop_in_paths`. Omission requires an empty list. Never derive approval
from the live manager response. Ambiguous whitespace and escaping fail closed.

Remote compares the manager's ordered paths and checks the existing generic
measurements under exclusion, including file identity across challenges.
It does not interpret directives or decide which settings are safe to back up.
The service must still be inactive, drained and free of pending reloads.
