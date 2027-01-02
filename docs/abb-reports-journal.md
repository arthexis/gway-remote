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
   and mode. Require the reviewed source-to-library chain below. If it fails, stop for separate review.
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


## SQLite provenance and process visibility

Keep DELETE unless every check succeeds. The only reviewed build is Ubuntu
Noble amd64 libsqlite3-0 3.45.1-1ubuntu2.15. The source includes the .13
LP #2171337 change under the newer FTS5 entry. In debian/patches/series,
0019-Avoid-an-obscure-race-condition-between-a-checkpoint.patch precedes
both new FTS5 patches. It rechecks the live WAL header salts after obtaining
reader slot zero. See the [upstream change](https://sqlite.org/src/vinfo/053bd3930f827156fd67ea4546a36227cffbb6f8bada3b5d1a7cf5f1867ac624).
Neither USN-9927-1 nor a larger suffix attests to that fix.

Reproduce the following review offline from the [Ubuntu archive](https://security.ubuntu.com/ubuntu/).
Verify dists/noble-security/InRelease with the trusted Ubuntu Archive 2018
signer F6ECB3762474EDA9D21B7022871920D1991BC93C. Match the signed SHA-256
entries for main/source/Sources.xz and main/binary-amd64/Packages.xz.
The reviewed snapshot was dated 31 Dec 2026 08:41:42 UTC. Index hashes rotate.

- InRelease SHA-256 3bf878ea42dcebc75e5a3c4e4d737603f45248646aa493974516250fa59f08e0
- Sources.xz SHA-256 d6df3004e02ffb5eabb145881aaee8fdb971a0eff9ece2b22adbc8807c44ebb0
- Packages.xz SHA-256 80158aaee608690ca2a9d253a8ecf7f457bbc962d5e2526d26686fdf6939cc9b

Match the exact sqlite3 version and hashes for the
[source archive](https://security.ubuntu.com/ubuntu/pool/main/s/sqlite3/sqlite3_3.45.1-1ubuntu2.15.debian.tar.xz)
and the [binary package](https://security.ubuntu.com/ubuntu/pool/main/s/sqlite3/libsqlite3-0_3.45.1-1ubuntu2.15_amd64.deb).
Read the series, patch and changelog from the source tarball. Stream the
library from the deb with dpkg-deb --fsys-tarfile and tar -xO. The four
reviewed hashes (source, patch, deb, ELF) live in BUILDS in the helper.
Any additional build requires a new reviewed entry. No package is installed
or downloaded by the workflow. Production verifies the actual library hash
and includes the reviewed chain in the private proof.

All six warehouse units must be present. Check every active Reports unit
and every PID in each systemd cgroup, including workers. Each must map the
same executable CPython SQLite extension and SQLite library by path, device
and inode as the helper. Require dynamic linkage via readelf. Reject stale,
extra, missing or unreadable mappings, hidden process inventories, unexpected
openers, nested cgroups or changed worker identities. Inspect descriptor
metadata only. No client command lines or data are recorded.

The unprivileged runner may be unable to read other users' maps or descriptor
metadata. In that case inspection is blocked. Do not grant access, elevate
privileges or skip clients. Require a separate review for a trusted inventory
mechanism. Point-in-time checks cannot exclude future ad hoc clients.
Do not dispatch with unscheduled clients or unreviewed timers. No production
compatibility or transition has been established by the archive review.
