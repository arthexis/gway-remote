# ABB Reports journal window

Use the owner-only abb-reports-journal workflow on reviewed main. It runs
locally as ubuntu, under the same deployment concurrency group and flock.
It never stops services, deploys software, changes permissions, edits
cursors, removes sidecars, installs packages or accesses a charger.

## Admission

1. Record available recovery points and the rollback owner before
   changing journal format. Identify all extra warehouse clients and timers.
   Do not proceed with a network mount, unreviewed file-copy jobs, duplicate
   aliases, unexpected database users or application connections that force
   rollback mode. Check service overrides and that every process uses the
   patched SQLite package. Unit start time is a guard, not a substitute for
   checking custom interpreters or bundled libraries.
2. Dispatch inspect with the installed Reports SHA. It uses the installed
   Python and a read-only database handle. Check host, package, WAL-reset fix,
   ext4, group-owned database and directory, available space, service identity
   and mode. On Ubuntu Noble only accept the backport with LP 2171337 or a
   verified patched upstream version. If it fails, stop for separate review.
   Do not update packages or restart services during this operation.
3. Within ten minutes dispatch backup-delete with that inspection. A private
   temporary 128 MiB prefix copy with fsync estimates throughput. The sample
   is discarded and never used for recovery. Abort before any writer pause
   if projected duration is at least 9.6 seconds. Hot caches can bias this.
   BEGIN IMMEDIATE gates all SQLite writers without stopping services.
   Readers continue. Writes can wait or fail transiently and require retries.
   Capture only under a clean DELETE journal with stable inode, size, lineage
   and cursors. Release the transaction on every exit. The cooperative budget
   is 12 seconds including acquisition, checked at 1 MiB boundaries. Kernel
   stalls are not interruptible by this check. Do not extend the budget.
4. After capture, release writers before private fsync, full integrity check,
   independent restore, second integrity check, cursor comparison and SHA-256
   checks of both databases and both lineage files. Require a successful run.
   If any step fails leave DELETE unchanged and retain private diagnostics.
5. Inspect again and review. Dispatch enable-wal once with the fresh inspection
   and exact successful backup-delete run ID. It must match the current main,
   installation, services, lineage, actor and private proof within one hour.
   Both hashes and the restored database are checked again. Newer cursor
   progress is valid. Never overwrite it. Do not proceed on a busy transition,
   changed identities or health failure. SQLite waits up to 250 ms per lock.
   CSMS and chargers must remain online.

## Verification and reversal

Check the job result, fresh mode, WAL/SHM group and modes, free space, unit
PIDs, dashboard and collector health, ingestion and per-source cursor progress.
For an uncertain outcome inspect again before acting. A failure after SQLite
returns WAL can leave WAL enabled. Do not assume automatic reversal.
Forwarders retry transient transport failures and advance only on exact ACK.
Check catch-up beyond the next retry interval (backoff can reach five minutes).
Never reset sequence numbers or send artificial transactions. Monitor WAL
growth during the separate reviewed backup and stop on its guard failures.

Reversal requires a fresh inspection, the same active revision and a separate
revert-delete dispatch. The checkpoint must report (0,0,0). A busy reader
or writer means stop, retain WAL and reconcile. Confirm all previously seen
sources remain and cursors have not decreased. Retain newer commits.
Never copy just the main file from a live WAL, discard sidecars, or restore
over new evidence. No other workflow should run in the transition window.
