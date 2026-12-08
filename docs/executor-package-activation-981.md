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
