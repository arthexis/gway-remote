# Physical two-slot rollback (#981)

Status: scoped managed-consumer maintenance integration and compatibility fixtures.
No installed root or service has been changed. This is not yet approval
to activate a physical-slot layout on a managed node or on Watchtower.

## Layout and retention

Use exactly two permanent physical directories, current and previous,
under the installation root. For a node, the existing Python import
path gway_remote is intended to remain a compatibility symlink to
current/gway_remote. Watchtower keeps current/run.py. State databases,
configuration, credentials, and systemd units are outside these slots.
A sealed slot contains a commit SHA and content hashes in
.slot-manifest.json; directory names are not revision identifiers.

The common scripts/release_slots.py engine uses one fixed temporary
staging directory (.slot-staging) and a build directory which is renamed
to it after sealing. An incomplete build is retained for inspection;
no repeated staging is allowed while it exists. No permanent directory
named after a commit or archive hash is created.

| Operation | current | previous | staging |
| --- | --- | --- | --- |
| Stable | B | A | absent |
| Stage C | B | A | C |
| Select C | C | A | B |
| Verify C, rotate backup | C | B | A |
| Commit cleanup | C | B | absent |
| Failed C, restore instead | B | A | C (temporary) |
| Verified restoration | B | A | absent |

Linux renameat2(RENAME_EXCHANGE) atomically exchanges two nonempty
directories on the same filesystem. There is no non-atomic fallback.
An initial install may have only current; the second successful
install creates previous. Explicit rollback exchanges current and
previous without another permanent copy. An identical staged revision
already in current or previous is not duplicated; the caller must
recognize the no-op or request an explicit rollback.

The root journal records the token, original identities, intent,
selected revision and committed retired inode. Before each selection
the engine requires caller-supplied evidence of an owned admission
fence and quiescent consumers. It compares the exact manifest identities
to determine whether a lost exchange acknowledgement requires any
action. After successful verification the final placement is committed
before removing staging; an interrupted removal can resume only on
the recorded inode, never current or previous. Files and directories
are synced before publication; directory exchanges and journal updates
are synced. Failure retains evidence. The caller must keep a durable
outer gate journal until physical finalization, receipt reconciliation
and verified service activation are complete. No thaw occurs in the
slot engine. First-install failure without a usable current requires
explicit recovery rather than pretending a rollback exists.

## Integration boundary

The node archive installer and Watchtower stager expose
--stage-two-slots for an explicit separate existing private test root.
They use their existing Git archive validation and the common sealing
engine. The new staging entrypoints refuse legacy archive roots and
unmanaged live aliases. The older installers refuse roots bearing
physical-slot markers, so they cannot silently resume accumulating
commit directories there. The explicit maintenance Ansible playbook now uses the new engine.
Ordinary legacy CLI upgrades of existing installations are refused before
creating a new commit directory; same-revision convergence and legacy
journal recovery remain available. Ordinary deployment/Ansible routes
refuse physical-slot layouts and pending slot markers. Fresh legacy
bootstrap is unchanged.

A physical Watchtower launcher records its exact manifest revision
in the real interpreter argv (--gway-release SHA) before imports.
The verifier can check this marker instead of a commit-named path.
This is trusted service-account identity evidence, not proof of all
mapped memory. Crucially, a stable pathname is unsafe if an old
process can lazily import after a directory exchange. The deployment
orchestrator must stop and verify all relevant consumers (not only
gateway and OAuth; include timers, bridge, inventory and other
runtime readers), hold the existing canonical and auxiliary gates,
then exchange, restart, check exact revision and health, and thaw
only after durable completion. On nodes, retain the existing executor
identity/package lock and durable gate, drain all transient workers
and audit any other readers of the package before exchanging.
Helper selection must resolve by sealed manifest identity rather
than remembering a mutable pathname. These integration obligations
are intentionally not bypassed by synthetic callbacks in tests.

## Existing installations

Do not delete or rename any installed directory as part of this PR
review. For a later authorized migration, inventory all old current
and previous targets and manifest hashes, check retained journals and
verify every reader has stopped. Stage and test the two-slot layout
under the existing deployment lock. Move only verified selected
release trees or use a verified copy when a legacy path must remain.
Preserve all pre-existing historical folders unchanged or move them
to an explicitly authorized archival destination outside the new
runtime namespace; never automatically garbage-collect them.
The resulting *managed* layout has two slots. A separate retention
decision is necessary before deleting any archived legacy releases.
Do not invoke old installers after migration.

## Acceptance

The CI fixtures use real directory exchanges, interrupted process
(SIGKILL), partial cleanup, tampered manifests, wrong token, explicit
rollback, three successive committed archive stages on each adapter,
real SQLite fences and real interpreter revision marker. These are
disposable local directories. They do not constitute a privileged
Watchtower or node rollback acceptance. The prolonged 300/900-second
harness remains unchanged, and profiles remain disabled.


## Scoped managed-consumer maintenance

SQLite is private implementation state, not a supported external interface.
No rescue target, whole-host process inspection, SSH shutdown, or user
manager shutdown is required. The deployment coordinator controls only
the reviewed GWay Remote consumer inventory.

`ansible/playbooks/release-slots-maintenance.yml` invokes either existing
installer with `--slot-maintenance`. The operation `apply` advances one
owned transaction through begin, selection, verification and finish. A
candidate health failure attempts verified restoration of the original
slot; ambiguous exchange errors are not treated as health failure. Use
the original token on interruption. Individual operations remain available.
An updater running inside its own execution worker is refused.

### Inventory and preparatory handoff

Before activation, provision the following **outside** the rotating
slots, as root-owned, nonwritable-by-other-accounts files:

- `.slot-entry.lock` (regular file, mode 0644, stable inode, never replace
  while the entrypoint exists).
- `.slot-consumers.json`, version 1, with sorted exact product unit names
  in `units`, optional `user_units` mapping account names to sorted exact
  product user units, and `entrypoints` listing the absolute stable
  launchers used by supported non-systemd callers. The inventory must
  contain **all** managed consumers of the package being rotated, not
  unrelated units. User-unit names are product-owned across their
  registered accounts. System-wide user drop-ins apply to that unit name
  across user managers. The coordinator addresses only listed accounts
  using systemctl --user --machine=ACCOUNT@.host. Unavailable managers,
  conflicting drop-ins, unstable units and missing evidence block progress.
- For a node with the dedicated SSH relay, install reviewed
  `scripts/slot-entry.py` at the stable root scripts path. Its fixed
  invocation is `/usr/bin/python3 -I ROOT/scripts/slot-entry.py ROOT`.
  Both the actual restricted ForceCommand and exact sudo permission
  must be reviewed and updated together, preserving the dedicated account,
  source policy and fixed protocol. No broader shell permission is needed.
  The launcher acquires a shared lock before importing the package and
  rejects pending maintenance; the coordinator acquires the exclusive
  lock. The current implementation checks the known SSH fragment and
  fingerprints the launcher, fragment and lock inode. A pre-existing
  legacy direct-module relay needs a one-time handoff and proof that
  earlier invocations have drained. This provisioning and effective SSH
  policy acceptance are not automated by this PR increment. Do not
  treat merely writing an inventory as proof of complete coverage.

No external SQLite consumer scan is performed. Other supported direct
entrypoints must be inventoried and protected before using this path;
an unguarded CLI/module invocation is not supported during a transition.

### Transaction

1. Capture original active/inactive unit states and fragment/cgroup
   evidence in the outer root journal. Preserve the sealed helper and
   exact manifest identity. Freeze admission; normal node workers drain
   naturally (bounded 100s coordinator wait, no cancellation). Retained
   experimental bindings remain a conservative compatibility blocker.
2. Install durable, unit-specific ConditionPathExists drop-ins, reload
   only the relevant managers, stop managed triggers before services,
   verify inactive state, zero main PID, no pending unit job and empty
   managed cgroups. Check the owned gate and inventory before every
   exchange. The original user manager and unrelated services stay up.
3. Adopt legacy release copies without deleting their original trees;
   select by manifest. Record selection intent before the physical swap.
4. Verify node import or start the two originally active Watchtower
   services for revision and loopback acceptance. Timers and other
   consumers remain guarded during the Watchtower verification phase.
   The current acceptance path requires both Watchtower services were
   originally active; it refuses rather than silently changing inactive
   gateway/OAuth states. Unit files themselves remain unchanged.
5. Stop the managed consumers again before physical backup rotation,
   finish the slot journal, restore the original unit states, verify the
   selected runtime, then thaw. The final bounded completion receipt
   records the token and layout so a lost final reply does not initiate
   another update. Enabled/disabled unit configuration is not changed.
   Systemd dependencies remain governed by the existing unit definitions.

The ordinary deployment entrypoints still refuse adopted roots, rather
than silently performing an unsafe legacy upgrade. The explicit apply
path is not yet an accepted unattended deployment for all existing hosts.
Actual inventory provisioning, effective relay handoff, unit and
manager compatibility, fresh physical bootstrap, full real service
acceptance and interruption testing remain pending. No installed
service, profile or execution limit has been changed in this work.
