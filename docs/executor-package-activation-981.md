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
then invokes the immutable candidate gate helper as the existing gateway
service account. The canonical requests ledger rejects new reservations
and dispatch claims using durable triggers (including legacy clients).
The preflight atomically refuses a transition if a dispatch claim remains
inflight or any negotiated profile binding is retained: an older gateway
may not interpret even a terminal profiled receipt correctly. Existing
ordinary receipt polling remains possible. After activation or a fully
verified healthy rollback, the exact correlation token reopens the gate.
An unhealthy or interrupted rollback retains the fence. The helper's
status/thaw operations require that original token; the operator must
verify the release and gateway/relay health before thaw. This is not a
complete barrier for separate health/coordination ledgers or for arbitrary
administrative pointer changes. Missing canonical gateway ledger blocks
the guarded playbook. Do not use old or standalone unguarded stage
installers to update an existing Watchtower. Actual privileged deployment
and rollback acceptance remain pending.

Immutable node helpers declare a literal capability version and supported
budgets. The installer chooses the highest declared version, preferring
the installed helper on ties; pre-manifest helpers are legacy capability
1. Manifests are inspected without executing target code. No capability
enables experimental profiles. The gate-aware installer must still be
used for downgrades.
