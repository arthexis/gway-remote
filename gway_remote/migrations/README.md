# Reviewed SQL migrations

`001_enrollment_record_id.sql` (#1359) introduces the immutable numeric
record ID while retaining the unique logical device name. The existing
host identity and optional execution eligibility relationships use the new
ID; their device-label columns remain unique compatibility fields during
this stage. This change does not modify eligibility or enrollment policy.

Run through the explicitly approved Watchtower enrollment schema migration
Ansible playbook, as a separate maintenance step before the enrollment
owner refresh. It requires protected existing storage, a quiesced owner
and explicit flags. The runner creates a private verified SQLite backup,
checks source schema and integrity, rebuilds the tables in one transaction,
compares the legacy projections, validates foreign-key integrity, and
preserves the optional table's absence. It refuses a nonmatching schema,
pending lifecycle work, or a ledger that changes during backup. The current
schema is recognized by the primary key and child relations; a second run
does not rewrite data. No normal service startup runs this migration.

Review and rehearse recovery on synthetic fixtures before a live change.
If either step fails, do not start the incompatible release. The existing
protected backup is retained for operator-reviewed restoration with the
matching prior code and quiesced writers. Do not disclose the backup or
its contents. No suspension or new enrollment functionality is included.
