# Maintenance review of 9abe58a6e9f7faccc945eca3d129eff8a28d0610

The selected 124 tests from a403e8d kept their results. All 138 candidate
tests and 172 subtests passed under Python 3.11.18. Ansible syntax passed for
release maintenance, 001, 002 and refresh. Synthetic fixtures only.

Atomic release, concurrent write exclusion within the transaction, 002
rollback, rejection of an empty catalog, TERM during stop, uncertainty after
attempt, changed disposition, current refresh and mismatched files passed.
A late synthetic session now prevents 001. Both optional policy variants
migrate and rerun without duplicate migration.

## Remaining blockers

The separate regression in this review fails all six subcases. In
enrollment_maintenance_preflight.py lines 52–65, ready returns current before
checking live sessions, pending resets or uncommitted operations. Unlike the
previous implementation, the shell now stops and refreshes even current
owners. Require drain for both schema states before stop and on recheck.
Keep disposition independent for recovery.

A stop does not persist across boot. The service is enabled at multi-user.target.
Between commit and verified activation (maintenance shell lines 75–85), an
abrupt reboot can launch the previous or partially copied package. Shell
signal handling cannot protect this interval. Ensure durable inhibition of
incompatible startup until verified activation or explicit recovery. This
is a source finding, not a reboot experiment.

The three unit substring checks do not validate the effective ledger path.
Package verification covers the files on disk, not the effective running
service arguments. Verify the expected ledger and executable before maintenance.
No production access or deployment was performed.
