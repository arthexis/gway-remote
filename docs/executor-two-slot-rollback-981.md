# Physical two-slot rollback (#981)

Status: isolated implementation and compatibility fixtures. Existing
installed roots and their deployment routes remain untouched. This is
not yet approval to activate a physical-slot layout on a managed node
or on Watchtower.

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
commit directories there. The original Ansible activation routes have
not been switched to the new engine.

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
