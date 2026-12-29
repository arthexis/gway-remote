# ABB Reports journal window

Use the owner-only abb-reports-journal workflow on reviewed main. It runs
locally as ubuntu, under the same deployment concurrency group and flock.
It never stops services, dispatches a backup, changes permissions, edits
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
3. Review the result. Within ten minutes run enable-wal once with the same
   release and inspection digest. Each attempt claims one receipt. The
   SQLite busy wait is 250 ms per lock attempt. No service outage is planned.
   If busy, stop and inspect. The one-second pre-change budget is not a
   hard bound on kernel I/O. Never kill a running SQLite change to meet it.
   For a necessary pause, arrange a separately reviewed Reports-only step,
   target under 15 seconds and restore prior services by 30 seconds. This
   workflow will not pause them. CSMS and chargers must stay online.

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
