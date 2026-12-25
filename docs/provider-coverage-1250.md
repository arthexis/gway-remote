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
