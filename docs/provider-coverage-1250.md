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
| Odoo | Installer holds deploy.lock and checks the installed revision | Bind helper deployment, gateway routing, local writers and outstanding effects. Apply native consistency requirements to reviewed local storage as described below. |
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

## Odoo helper and storage boundaries

The disposable integration model requires a separate reviewed Odoo scope and
a fresh matching observation at every sample. Production needs authenticated
bindings for the capture selection, gateway registration and effective route,
installed executable, declared runner and rollback generation. Different
revisions must each be verified in their own role. A changed binding requires
a new review. The fixture strings stand for those bindings only.

A remote upstream with independently established absence of local database
and filestore needs the local helper boundary. Fence publication, prune,
direct Ansible and CLI writers, gateway and helper requests, units, jobs,
credentials, artifacts, receipts and retries. Reconcile in-flight and uncertain
upstream effects that can still affect the captured state. An idle deploy
lock alone cannot establish any of this. Preserve all additional reviewed
writers. An unresolved operation blocks the sample.

Local storage requires the same protections plus a held native database
snapshot paired with its filestore generation and migration settlement.
Split, incomplete or unknown storage fails closed. A missing process,
unreachable endpoint or absent default directory cannot prove scope.
Inventory alternate storage, containers, mounts and delegated writers
under continuous exclusion before using a real adapter. Remote application
data is outside a helper-only capture and needs its own recovery contract.

No live scope detector, backup permission or historical reconciliation is
provided. The fixture neither contacts the upstream nor reads credentials.

### Unregistered helper reader

`gway_remote/maintenance_odoo.py` is an offline library with no command,
service hook, registry entry or admission call. Its configuration reader
uses installed-provider discovery, the protected gateway policy loader and
the deployment broker's path checks. It binds the complete registrations
(including distinct revisions), policy digest and three executable digests.
It does not execute those files. The independently reviewed service owner
must first verify the policy path and expected digest. This fingerprint
cannot identify the active in-memory route by itself.

The supervisor must supply all of the following under a common hold.

* Bind the capture selection and a complete inventory to the active gateway
  service generation, effective tool routes, node identity, operator account,
  boot, loaded provider code and upstream identity. Use a separately
  authenticated non-secret route binding. Never derive it from a configured
  URL, decrypted credential bundle, process absence or a health response.
  Reject unknown storage, local storage in helper mode and route fallback
  without independent coverage. Keep the native path for local storage.
* Retain each reviewed lock description through release. The helper borrows
  named descriptors from their existing owners. Bind the complete role to
  device/inode mapping independently. One deploy lock cannot cover every
  role. Check direct writers, leases, unit jobs, descendants, retry queues
  and surviving effects separately. Descriptor snapshots cannot detect a
  cooperating owner unlocking and relocking between samples.
* Provide separate, challenge-bound indexes from durable intent records and
  authenticated final receipts. Each row binds request, attempt, target and
  payload (one digest), and independently verified settlement evidence.
  Normalize only after validating the native outcome, no remaining work,
  complete sequence coverage and crash recovery. An unknown final result
  must never be converted to a receipt. Omission from both indexes cannot
  be detected by a join. The independent inventory owner must establish
  completeness. A changed ledger invalidates the entire hold.

The reader returns only unverified coverage and never admits a backup.
The existing Odoo observation proposal requires a native database witness
and owns its deploy descriptor internally. Before integration it needs a
reviewed helper mode, a borrowed descriptor interface, a production writer
inventory and authenticated effect readers. Test its native and helper
paths with private synthetic fixtures, including interruption, missing
receipts, descriptor substitution and concurrent direct installers. No
database server or customer connection is required for those contract tests.

### Provenance and hold lifetime

The offline supervisor in `maintenance_odoo_evidence.py` opens existing
owner lock inodes once, in the supplied reviewed order. It does not create
locks, pass descriptors to evidence producers or reacquire between samples.
The same descriptors remain held through the final observation. The lower
level borrowed-descriptor reader alone cannot guarantee this lifetime.
Use only one acquisition layer. Simulated contention establishes the kernel
lock behavior, not participation of direct installers or privileged writers.

The trusted supervisor supplies the existing authenticated principal, node,
repository revision, request, source and resource plan independently.
MaintenanceFence provenance checks use a local boot and monotonic sample.
Each owner response needs a separate authenticated digest lookup for the
specific role and challenge. No response can name the digest verifier or
pass its own digest to that lookup. Configuration, selection and lock-set
bindings travel with every observation. A shorter owner lease shortens the
whole observation. A changed service generation, executable, upstream or
fallback inventory invalidates the reviewed route.

The inventory owner supplies a checkpoint over all reviewed effect keys and
their independent settlement bindings. Intent and settlement readers must
each match it, even if both would otherwise omit the same pending effect.
Producers must supply a canonical list ordered by request, attempt and
target. The owner must prove completeness from native durable sequencing,
including crash recovery, before authenticating the checkpoint.

Only test doubles currently supply the independent channels. In particular
a locally recomputed digest does not authenticate an issuer. No issuer,
new key, network protocol, additional authority or live provider has been
installed. Integration is blocked until independent existing authority can
supply each role, the in-memory route, an atomic complete ledger checkpoint,
and proof all writers participate for the entire capture. The checks only
consume such evidence and never issue it.

### Local identity and descendant measurements

`maintenance_provider_facts.observe` is an unregistered reader. Supply
independently approved per-source hashes of the installed and gateway
registrations, including executable bytes and any declared runner bytes.
A missing side must be explicitly absent. A disabled entry, missing lock,
unreviewed registration or changed code stops the series. A matching
registration says nothing about a service's loaded route or imported modules.
Never derive the approved pins from the invocation being verified.

Supply the host boot ID, namespace identities and mount ID from a trusted
host supervisor and the expected subtree identities from an independently
fenced manager inventory for that boot. The reader checks the actual unified
hierarchy and the kernel's recursive populated field. Missing cgroups are
unknown, including after a service disappears. For inactive services the
supervisor would need an existing, dedicated, retained parent subtree or
a separate reviewed proof. The reader never creates or freezes a group.

Keep the publication and owner locks held across the complete context.
A working publication fence shared by every publisher has not been
demonstrated. The kernel checks cannot prove past continuity or prevent
new starts. Manager jobs, container escape from scope, detached descendants,
additional non-MCP writers and durable effects require independent coverage.
The reader reports only counts with effects unverified. The five names
in tests are synthetic. Neither fixture success nor the absence of a
registered provider establishes live scope. There is no caller in admission.

Publication measurements include the policy file, containing directories and
manifest identities across the series, even for replacement with identical
bytes. Metadata is a reason to reject detected churn, never proof of continuous
exclusion. Treat unsupported hierarchy, namespace or registry layouts as
unverified. The kernel subtree check requires a single unshadowed cgroup v2
mount and an independently reviewed host identity.

### Repository publication join

A single trusted owner process must authenticate the loaded Repo observer
(arthexis/gway-repo#31) and expected launchers before entering its context.
While retaining the native inventory lock, enter `maintenance_repo.with_repo`
in the reviewed order with the other held bindings. Supply the native reader
directly, never a serialized result. Remote verifies the same kernel descriptor
by device and inode, rejects duplicate descriptors and independently checks
the published manifest and installed revision around each fresh challenge.
It does not acquire or release the Repo lock. Abort on any exit failure from
either context, including the native observer after the joint reader exits.

The tests exercise the join protocol with a fake native callback and real
flocks. Cross-package acceptance still requires both independently authenticated
packages, the protected manifest, a manager inventory and all other boundaries
in an isolated Linux environment. No registration, activation or acceptance
of incomplete effects follows from the join.

### Isolated cross-package validation

The LCD join retains both the native shared reader (which excludes managed
publication) and a separately pinned, exclusively held manager boundary.
It accepts only an inactive loaded renderer without a job or PID. A live
renderer or a missing manager boundary blocks this join. No lock is promoted
to installer authority. This does not provision a systemd manager fence.

For a disposable Linux **non-root** test, prepare clean reviewed checkouts
of gway-repo at a6063b1c50f4c5625ded2c9d66f5a7068b5a2345 (same tree as
#31 fd6b0175ea94515bb8e25bd09956d1b2a6e96a17) and gway-lcd-sound at
fb838816550cf3c94955f325db8584f2212fab19. Set REPO_SOURCE and LCD_SOURCE
to those absolute directories. Verify both revisions and clean working
trees before loading their code. Use a fresh Python 3.12 environment with
pytest from the reviewed Remote checkout. Run from its root.

```sh
export LCD_SOURCE
PYTHONPATH="$PWD:$REPO_SOURCE/src" python3 -B -m pytest -p no:cacheprovider -q tests/support/owner_join_linux.py -k "not four"
```

This explicit test is separate from ordinary CI and requires no fetch,
service, credentials or hardware. It imports the native Repo and LCD readers
and exercises the Remote join with temporary releases, real kernel locks
and synthetic administrative ownership, gateway policy, cgroups, manager
boundary and renderer data. This verifies interoperability only. The
operator must still demonstrate real manager and registry exclusion,
independent host identity, actual cgroup coverage and durable effects.

### Coordinated AgentOps observation

Use an independently verified AgentOps checkout at
b0e23a17ffa53033dcc3e68268f8ade50926c214 (#258) with the Repo and LCD
sources listed above. Set OPS_SOURCE and LCD_SOURCE to the absolute reviewed
checkout paths. This is only an explicit non-root fixture invocation.

```sh
export OPS_SOURCE LCD_SOURCE
PYTHONPATH="$PWD:$REPO_SOURCE/src:$OPS_SOURCE" python3 -B -m pytest -p no:cacheprovider -q tests/support/owner_join_linux.py
```

The joint fixture uses temporary provider roots, independent fixture locks
and synthetic indexes. It calls AgentOps held_owner_boundary, the #255
release reader through maintenance_effects.observe, Repo publication and
LCD observation in the same process. The existing AgentOps release lock
is borrowed by identity. Remote checks the challenge and time, configured
capacity, exact checkpoint digest, active and previous release, history,
publication digest, launcher and eight service/timer transitions. Check the
configured revision separately from the broker runner revision. The current
symlink is a measured identity only. It must be explicitly pinned and the
reader opens the independently named canonical release executable. There
is no general permission to follow links or execute provider code.

A real owner supervisor must supply approved in-process code, fresh reviewed
identity pins, per-boot checkpoint and two independently authenticated sources
for complete intent and final cleanup coverage. Never populate these from a
provider response. Every direct installer, rollback, publication, manager,
prune and external workspace path must participate continuously. The
fixtures simulate these producers, cgroups and systemd. A missing writer
or unresolved effect still blocks integration. Neither the readers nor the
fixture are registered in maintenance admission.
