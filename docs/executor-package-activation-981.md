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
refuses an inflight dispatch claim; transitions to legacy versions also
refuse any retained negotiated profile binding, even terminal. Compatible
profile-aware releases may retain validated terminal bindings. Existing ordinary receipt polling remains possible.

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

The journal now also records the original gateway and OAuth service
unit bytes (bounded, private mode 0600 journal; only known root-owned
0644 regular unit files are accepted). Rollback restores those bytes
with file and directory fsync. Finish checks restored bytes or the
selected release unit contents. The candidate launcher re-execs the
two long-lived service modules using the immutable absolute run.py path
before import. Finish verifies systemd MainPID, ActiveState, FragmentPath,
the service UID, interpreter inode, immutable argv and stable process
starttime. This is process identity evidence for the trusted service
accounts, not cryptographic attestation of arbitrary process memory.
Legacy launchers using only current/run.py cannot satisfy this check;
a rollback to them remains fenced pending independent operator review.
Additional timer/bridge unit backups, same-revision rollback with
different unit bytes, and privileged acceptance remain pending.

The canonical ledger now fences periodic health receipt INSERTs and
refuses unresolved uncertain/dispatched probe claims. Existing result
updates are allowed. The configured AgentOps coordination and canary
ledgers receive token-owned admission triggers on reservations and
quota probes; an outstanding reservation prevents freeze, not release.
The root journal records auxiliary ledger membership before acquiring
the first gate. Preflight reports busy auxiliary ledgers before preparation;
the auxiliary gates are acquired in deterministic order before closing
primary execution admission. Every individual acquisition revalidates
ownership and readiness transactionally.

A confirmed auxiliary freeze or primary drain rejection during a new
preparation invokes compensation under the same runtime transition lock.
The exact original pointer, both immutable manifests, original unit
snapshot and running process identities must still match; the original
token and auxiliary membership must agree. Only owned fences are thawed
using the existing gate helper. The untouched journal is archived
byte-for-byte in the private preparation receipt directory only after
all fences are confirmed absent. Deployment still fails, with a validated
recovered diagnostic. No reservation or execution receipt is removed.

Timeouts, lost acknowledgements, changed ownership, incomplete
compensation or any uncertainty about activation remain fail-closed.
For a partially acquired `prepared` transition, an independent authorized
root operator can use the reviewed stager's `--operation recover-prepared`
with the exact journal target revision and original token, after proving
that no previous deployment or gate helper is still running. It validates
the unchanged original runtime and follows the same compensation and
archival procedure. It refuses a frozen/verified transition, changed
units or process identity, foreign fences, or changed membership.
Do not use a new token, edit the database, remove the journal, or retry
a deployment to bypass an unresolved transition. Coordination
preflight requires existing configured private databases. Federation
read-only observations and remote producer receipt operations are not
a general service-quiescence barrier. A stale unresolved periodic
receipt or retained active coordination reservation can block a
transition; never discard the evidence to force progress.

Old/hand-edited installers and arbitrary root pointer writes remain
unsupported; the new stager cannot constrain arbitrary root actions.

The history migration design is in
[executor-identity-receipt-migration-981.md](executor-identity-receipt-migration-981.md).
The isolated `node_exec_receipt_migration.py` prototype snapshots an
owned fenced ledger and creates a NEW fenced private destination.
No live database replacement, cross-account orchestration, policy
switch or production history migration is enabled.

Immutable node helpers declare a literal capability version and supported
budgets. The installer chooses the highest declared version, preferring
the installed helper on ties; pre-manifest helpers are legacy capability
1. Manifests are inspected without executing target code. No capability
enables experimental profiles. The gate-aware installer must still be
used for downgrades.

### Watchtower recovery watchdog

An ordinary reviewed Watchtower MCP rollout can opt in with
`mcp_enable_recovery_watchdog=true`. The rollout installs the root-owned
stager copy and starts `gway-mcp-recovery-watchdog.timer`. Keep the opt-in
setting in the rollout configuration to refresh the installed stager on
subsequent rollouts. The timer checks once a minute through systemd and
does not depend on MCP connectivity.

On a guarded preparation, the gate helper inherits the read-only runtime
transition lock. If the stager dies after the helper acquires a fence, the
helper still holds that lock until it exits. The watchdog uses the existing
Ubuntu operator deploy lock and the runtime transition lock, then uses
the same journal token and original-runtime proofs as `recover-prepared`.
It can only recover a `prepared` journal written with the inherited-lock
contract. Older, frozen or verified journals require independent operator
inspection. A refused recovery leaves the journal available and raises a
failed systemd unit with a sanitized reason in the journal.

Inspect the local status with
`systemctl status gway-mcp-recovery-watchdog.service` and
`journalctl -u gway-mcp-recovery-watchdog.service`. A lock-held message
means recovery was deferred; a blocked message requires investigation.

For staging acceptance, use an isolated Watchtower and disposable copies of
the primary and auxiliary ledgers. Interrupt the stager after the freeze
commits but before the stager records its acknowledgement. Check that the
watchdog defers while the gate helper holds the transition lock. After the
helper exits, verify the original runtime and both services, compare the
archived receipt SHA-256 to the pre-recovery journal, and check that the
admission gates are empty and existing ledger receipts are intact. Submit
`/usr/bin/true` through the staging gateway using the ordinary authenticated
MCP execution tool and require terminal success with exit code 0. Run the
interruption test only against the disposable staging ledgers.
