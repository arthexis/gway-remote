# Identity receipt migration contract (proposed, not enabled)

Status: design only. The existing empty-ledger identity transition remains
the sole automatic cutover. No source or target ledger is modified by
this proposal. A separate reviewed implementation and operator acceptance
are required before any history-bearing cutover.

## Invariants

- A node request ID has one meaning for its lifetime, regardless of Unix
  executor account, gateway revision, or retention compaction. Preserve
  command bytes or their existing digest, node, purpose, runtime budget,
  timestamps, terminal status, output bytes, and truncation exactly.
- Preserve all tombstones, health-purpose bindings, periodic slot records,
  high-water marks and priority windows. Never reset clock history to
  make a cutover pass. Preserve gateway principal, host-key and profile
  bindings in the existing gateway ledger; do not reissue a request.
- No migration of queued/running jobs or staged cleanup records. Both
  identities must have owned admission fences and verified empty
  executor cgroups. Missing evidence means no cutover.
- Do not copy a live SQLite file, its WAL, or a root-executed SQL dump.
  Read history using a consistent snapshot under each original account.
  Never treat untrusted database contents as executable SQL.
- A retired ledger remains fenced. Do not delete it, truncate it,
  reset the gate, or reuse its ID namespace. No force-thaw.

## Transaction design

| Phase | Durable evidence | Recovery |
|---|---|---|
| PREPARED | Root journal: unique token, node, both account UIDs, exact package releases, state-directory identities, schema contract, prior selected policy | Verify ownership and paths; resume only same token |
| FROZEN | Both ledger fences, gateway node admission coordination, verified drain and cgroup emptiness | Recheck fences; no cancellation or replay |
| EXPORTED | Read-only consistent logical snapshot of both ledgers, row counts, canonical digest per table, schema version, source token | Re-export only while both gates remain owned; compare digests |
| STAGED | Private destination database created as target UID; fixed schema and validated rows; no source or existing target mutation | Discard only uncommitted staging artefacts after evidence; never active ledger |
| PUBLISHED | Destination fsync, atomic pointer/file publication within target state filesystem, fsynced parent, preserved previous destination snapshot, target migration marker | Verify exact hashes and target gate before selecting identity |
| SELECTED | Root policy and relay verification, exact target ledger identity, source still frozen | Restore original policy only before target thaw; verify both ledgers |
| VERIFIED | Gateway result/duplicate/cancel compatibility tests, durable target commitment marker, root journal fsync | Finish same selection only |
| COMPLETE | Target gate reopened; root journal records selected account and target digest | Retain source fence; reverse change requires new migration |

Do not use ATTACH across independently owned databases as the atomicity
mechanism: separate files, journal modes and power-loss behavior make
cross-database atomicity unsuitable for this contract. The root journal
is the transaction coordinator and every publication step is individually
durable, idempotent and correlated with the same token. Lock ordering:
root deployment lock, gateway admission fence, node identity fences, then
individual SQLite write transactions; no nested write lock across ledgers.
Bound work and release the lock between explicit recoverable phases;
never hold a network call inside a SQLite writer transaction.

## Receipt merge rules

Initial implementation should require an empty destination history and
preserve its separate owned fence. A later bidirectional implementation
must construct a deterministic union: an ID present in both histories
must have exactly equivalent immutable bindings and receipts; any conflict
is a hard stop, not last-write-wins. A full receipt and equivalent
tombstone may be merged only when the existing tombstone digest, status,
purpose and profile are verified; preserve the richer receipt. An
unverifiable tombstone conflict is rejected. No synthetic terminal state.
Periodic high-water marks take the maximum only when validated against
the clock and both histories; incompatible priorities require explicit
review. The merged history must obey storage ceilings without dropping
IDs. Refuse unknown schema versions, unknown columns or unrecognized
purpose rows, orphan cleanup/profile records, active state, nonzero
profile-transition permission, and foreign node bindings.

Canonical evidence uses fixed table/column ordering, typed and
length-prefixed values (including NULL and BLOB), primary-key ordering,
SHA-256 and counts. Compare logical content, not SQLite file bytes.
SQLite integrity_check and application invariants are both required.
Snapshot creation uses the SQLite backup API or a read transaction
under the source account; transfer a bounded data-only snapshot through
a reviewed root coordinator to the target account, with mode 0600,
ownership checks, no symlinks and no externally readable output.
The destination imports through explicit parameterized statements using
a migration-only transaction which can populate rows while its owned
fence remains closed. Do not disable the admission trigger globally or
expose a migration bypass to normal workers. A private staged DB may
load validated data before installing its fence, then verify it before
atomic publication. Check journal/WAL sidecars and directory durability;
never replace a database while any old connection can still write.
If old connections cannot be excluded, refuse publication.

## Acceptance before real migration

1. Fixtures with terminal receipts, binary output, tombstones, both
   profiles, probe-purpose rows and clock markers; verify exact replay
   denial, output and budget before/after migration.
2. Concurrent duplicate, old-account late submit, conflicting IDs,
   stale profile state, missing cgroup evidence, full ledger, unsafe
   paths, wrong token, unknown schema: all fail closed.
3. SIGKILL before/after each fsync and rename, database commit, policy
   switch and thaw. Reopen after process restart; no second launch.
4. Actual old/new gateway and worker readers on copies. If an older
   release cannot interpret migrated history, prohibit that rollback.
5. Once the target has admitted any new work, rolling back the old
   policy alone is prohibited; perform a new reverse migration with
   a fresh journal and verified union. Do not silently discard new IDs.
6. Privileged end-to-end test from independently authorized operator
   outside existing transient executor jobs, with synthetic state and
   separate service context. The installed 60-second cap and the
   300/900-second soak harness remain unchanged.

This design does not yet implement the snapshot serializer/importer,
gateway per-node coordination, cross-account filesystem publication,
or a privileged migration. No production activation is authorized.
