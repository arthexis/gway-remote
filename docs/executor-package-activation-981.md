# Executor package activation fence (#981)

Managed-node package activation is serialized by the existing root archive
installer (no extra service). It uses a root-owned transaction journal at
`/opt/gway-remote/.executor-update.json` and a durable SQLite admission
fence in the selected executor's existing ledger. The freeze and admission
transactions serialize using SQLite write locks. Existing requests can
finish and be polled; all new inserts, including legacy submitters, are
blocked. A managed provisional receipt cannot be overwritten by legacy
terminal writes. Never remove the gate or edit receipts by hand.

The installer stages a committed immutable package, freezes, drains the
ledger and checks the selected user's systemd units and kernel cgroups,
then swaps the package pointer and verifies the installed import as the
selected account. Only after the pointer is durable does it thaw. A
verified rollback restores the previous pointer before thaw. A failed
rollback, missing evidence, or interrupted install leaves the journal and
fence intact. The ordinary deploy fast path refuses an unfinished journal.

The fence must be operated from the existing authorized deployment
operator outside any gway-exec transient unit; otherwise the update can
wait for its own job and must fail closed. Do not exempt that unit. This
is a package activation gate, not a defense against arbitrary local
administrative or executor-account database edits. Identity migrations
have their own cutover mechanism; do not combine an identity migration
with package rollback until cross-identity draining has been validated.

## Recovery (explicit authorized local administrator only)

Use the **gate-aware** archive installer revision, not an old installer
that does not implement the transaction. Inspect the root-owned journal
and the current package symlink. The release selected by the operator
must be the exact relative path recorded in the journal (or `legacy`
for an existing pre-archive directory). If the live pointer is missing
or unrecognized, stop: independently restore and verify a known package
before recovery. Never discard the journal, provisional receipts or
SQLite gate to force progress.

The gate-aware installer supports:

```sh
sudo /usr/bin/python3 scripts/install-package-archive.py \
  --root /opt/gway-remote --recover-executor '<expected relative release>'
```

This acquires the same root transaction lock, checks the selected identity,
requires the current package to match the named journal release, verifies
the installed worker import, checks any pending pointer, and drains before
thawing. It does not install a package or choose a rollback target.
An unavailable user manager, cgroup evidence or SQLite state remains a
blocking condition. No jobs are cancelled or replayed as part of recovery.

A downgrade must use the **new gate-aware installer** to activate the
previous immutable release. Running an old checkout's installer directly
is not a supported rollback. The gate-aware release must be retained as
a helper. The fence persists across mixed-version database users; a
legacy reconciliation attempting to erase a staged receipt fails closed.

Production command timeout remains 60 seconds; systemd runtime cap 70
seconds and cleanup grace 2 seconds. The 300-second profile remains
test-only. The bounded installer drain is a separate administrative
deadline (100 seconds plus bounded initial verification); it does not
extend any job's execution budget.


## Identity and Watchtower transition barriers

The candidate identity role now calls `scripts/executor-identity-transition.py`
before the policy change. It shares the archive installer lock, writes a
root-owned fsynced journal, and freezes both account ledgers with the same
token. The prior account must have no live executor units; the selected
account is checked again before thaw. Both ledgers must be empty of all
retained request IDs, tombstones, cleanup, profiles and periodic replay
markers. This is a conservative empty-ledger cutover, not a history
migration. An attempted switch with known retained history is refused
before creating the journal; the atomic freeze repeats that check.
The inactive account remains fenced even after successful activation or
verified rollback, to reject late calls from previously authenticated
processes. The completed journal records that ownership. Additional
cross-identity changes require independently reviewed migration/recovery.
Ordinary package activation refuses a pending identity journal; the
unprivileged deploy fast path does not certify any identity journal.

If acquisition of either gate was interrupted, the root operator may
explicitly resume the *same* journal token while the original identity
is still selected. This only repeats idempotent fence acquisition. It
never launches a job or changes identity. After the actual policy and
relay have been verified, finish/rollback reopen only the selected
account. Interrupted policy changes, inconsistent receipts or a crash
after thaw but before writing the completion journal still require
operator review; no automatic force release is implemented.

Watchtower's playbook stages the candidate without switching the pointer,
then creates a root-owned mode-0600 `/opt/gway-mcp/.runtime-transition.json`
under the runtime transition flock. It binds the correlation token, exact
previous and target commit SHAs, and both immutable manifest SHA-256
digests. All release files/directories and parent are synced before
publishing the prepared journal. Every guarded operation rechecks the
manifest contents. The canonical requests ledger rejects new reservations
and claims with durable triggers (including legacy clients). Preflight
refuses an inflight dispatch claim or any retained negotiated profile
binding, even terminal. Existing ordinary receipt polling remains possible.

Only the journal-bound target may be activated, and only the journal-bound
previous release may be restored. Pointer replacement and its parent
directory are synced. The standalone stager may stage files, bootstrap
an empty prefix, or verify the same revision; it cannot advance an existing
pointer without the guarded operation. Pending journal blocks ordinary
deploy, Watchtower automatic deploy and direct playbook convergence,
including the ordinary fast path. A missing current pointer with retained
previous history is not a bootstrap.

For authorized independent recovery, use the reviewed stager script with
`--operation resume --revision TARGET_SHA --token ORIGINAL_TOKEN` while
the original pointer is still selected, if the prepared freeze was
interrupted. This only re-acquires the original idempotent fence. After
the journal is frozen, `activate` requires the target SHA; `rollback`
requires the previous SHA. Never use a third SHA. After verifying the
selected pointer, original/restored unit files, actual service revision
and gateway/OAuth health, an authorized root operator may call
`--operation finish --revision SELECTED_SHA --token ORIGINAL_TOKEN --verified`.
The verified phase is fsynced before thaw. A lost thaw acknowledgement
can be recovered using the exact same selection; if the owner gate is
already absent, finish removes only the journal, not a new gate or
pointer. The flag is an explicit operator attestation, not itself a
runtime health proof. An unhealthy rollback retains the fence; a
prepared journal with a rejected freeze or missing ledger requires
operator review. Do not remove a journal or force-thaw.

Separate health/coordination ledgers remain outside this barrier.
Actual privileged service rollback, durable copies of the pre-transition
unit bytes for recovery across controller loss, and runtime process
revision attestation still need acceptance. Old/hand-edited installers
and arbitrary root pointer writes remain unsupported; the new stager
cannot constrain arbitrary root actions.

The history migration design is in
[executor-identity-receipt-migration-981.md](executor-identity-receipt-migration-981.md).
No history migration is yet implemented or enabled.

Immutable node helpers declare a literal capability version and supported
budgets. The installer chooses the highest declared version, preferring
the installed helper on ties; pre-manifest helpers are legacy capability
1. Manifests are inspected without executing target code. No capability
enables experimental profiles. The gate-aware installer must still be
used for downgrades.
