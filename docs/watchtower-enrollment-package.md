# Enrollment package maintenance (#1368, #1367)

Use the existing protected enrollment workflow. First run only inspect_schema
on the reviewed main revision. Inspect opens the ledger read-only and performs
no staging, package imports from the install, service changes or file writes.
Require schema ready, active owner, absent fence, ready drop-in directory,
installed_inventory_ready=true and installed_unknown_extra_count=0. Reconcile
installed_retired_sha256 with the reviewed release before separately authorizing
apply. Require installed_inventory_complete=true as well. A null extra count means
the traversal failed. installed_inventory_errors contains only fixed scope and
reason codes with counts. Parent, checkout and installed_root failures prevent
safe traversal. For individual entries, reviewed, retired, cache and other
identify the affected class. Unsafe directories are never traversed. The
observed_* fields describe only successfully inspected siblings, not totals.
Missing matches are inconclusive. Never infer identity from counts or change
ownership or permissions based on a diagnostic alone. Apply always uses strict
inventory and stops at the first error.

At 8463712ebeb3b2ba366a5848fe2164755944c505 the package had 333 files.
Four were retired by 4c3fb5b5. Seven earlier removals might survive cumulative
additive refreshes. The allowlist in gway_remote/enrollment_package.py binds
each relative path to SHA256 of its final blob before removal. Reproduce each
with git show REV^:gway_remote/NAME.py piped to sha256sum. The retained digest
covers sorted JSON mapping all 329 remaining paths to hex SHA256. A matching
ledger module alone cannot certify this package. A different retained tree,
unrecognized extra or changed retired blob requires separate review. The other
accepted tree is the exact reviewed checkout with optional accredited residues.
Tickets include directories. Only ancestors of authenticated files belong to
the expected layout. Unexpected directories, even empty ones, contribute to
installed_unknown_directory_count and installed_unknown_extra_count. Inspection
never prints their names. Only protected, nonempty CPython cache directories
containing exclusively derived entries with matching source files are excluded.

The operator lock covers inventory through activation. After the boot fence
and stop, the helper verifies the original ticket, stages only reviewed source
under /opt/gway-remote-watchtower/.enrollment-recovery-* (root 0700), syncs
and atomically exchanges directories on Linux. The old gway_remote directory
remains there intact, including caches. No cleanup or in-place overwrite.
The normal refresh still uses its existing Ansible copy. Maintenance verifies
both trees before SQL and the installed tree again before activation.

## Recovery

Keep the owner stopped and the persistent fence armed on any uncertain outcome.
Record the revision, service state and recovery location privately. Determine
which side of the exchange completed by hashing both trees against the original
inventory and reviewed checkout. An interrupted staging directory can contain
new code. Preserve it too. Check ledger disposition and integrity read-only.
The pre-transaction SQLite backup is enrollment-pre-001-002-*.sqlite3 in
/var/backups/gway-remote-watchtower/enrollment. An already-current database
receives no SQL changes. Never replay automatically.

Prefer completing verification with the reviewed package on a current ledger.
For separately authorized rollback, retain the failed state and reconcile any
later writes first. Check the original backup's integrity, schema and records on
an isolated copy. Restore the matched ledger via SQLite backup under quiescence
if committed, then exchange the verified original directory back under the fence.
Verify the matching schema, source hashes, launcher and unit before an operator
releases the fence and checks service health. Never pair legacy code with a
migrated ledger. Stop for investigation if either recovery point is uncertain.

Run python3 -B -m unittest tests.deployment.test_enrollment_package in a full
clone to rehearse the old Ledger constructor, eligibility DDL, package exchange,
SQL upgrade and saved originals without any production paths.

## Interpreting rejected files

A failed child prevents exclusion of its cache directory. The directory then
contributes to the unknown count even if every observed extra file is known.
Compare observed_unknown_directory_count and observed_unknown_cache_directory_count
with observed_unknown_extra_count. Observed retained-tree matches concern only
the successfully inventoried common paths.

For group-writable entries, rejected_group_writable_counts separates cache naming
patterns by sibling evidence without reading bytecode. A name is no proof of
cache provenance. Only a bounded, stable, single-link regular file at a reviewed
retired path with the exact historical hash can appear in
rejected_retired_match_sha256. Those files remain rejected even on a match.
Do not relax permissions, normalize modes, delete files or authorize exchange
from this diagnostic. A separate recovery plan must preserve and verify the
original tree and ledger before any remediation.

## Explicit quarantine exception for inspection 52828772006

The retired file observation "changed" is inconclusive. A read can update
atime and trigger the old stat comparison. A digest mismatch has a separate
code. Never use this evidence to activate or restore rejected files.

The default workflow remains strict. Only after separate operator approval
covering preservation of untrusted bytes, downtime and the migration may the
admitted main workflow combine quarantine_legacy=true with apply_migrations=true
and inspect_schema=false. This exception replaces the complete-inventory
prerequisite above only for that workflow choice. It requires a new inventory
under the operator lock before the fence, before stop and again after stop.

Only legacy-pre-windows is eligible. Require the exact 329 retained files,
the seven protected historical matches, three other group-writable reviewed
retired paths and four group-writable CPython cache entries with retained
siblings in one cache directory. No content of the seven writable files is
trusted. Other protected caches must map to existing package modules. Reject
unknown paths, links, unexpected modes, writers and unstable identities. The
Linux filesystem must support read leases and atomic directory exchange.
Do not bypass an unavailable lease. The operator lock and root-owned directories
remain prerequisites. A competing privileged administrator is outside this model.

Under the fence, preserve the complete original directory by exchange into a
fresh root-only 0700 .enrollment-quarantine-* directory under the install root.
Also store a private 0600 manifest of paths, identities, modes, owners and
file SHA256 and seven independently verified 0600 .bin copies, at most 56 MiB
in total, named by SHA256 of the relative path. Keep this evidence private.
Only the new reviewed tree is staged. No original mode changes, deletion,
imports or automatic restoration. Verify both sides before the existing
transactional SQLite backup and migrations. No changes to ordinary refresh.

On interruption retain the fence, both trees, independent copies, manifest
and ledger evidence. Determine exchange and commit state before recovery.
Do not execute or swap back the quarantined directory. To roll back, separately
authorize recovery from an independently reviewed clean historical build
compatible with the verified pre-migration ledger. If SQL committed, preserve
the new database and reconcile later writes before restoring the matching
backup under quiescence. Otherwise verify the original ledger. Verify clean
code, launcher and schema before any supervised fence release.
