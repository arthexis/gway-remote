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

## 002 — bootstrap profile catalog (draft #1361)

`002_bootstrap_profiles.sql` is additive and transactional. It preserves existing
bootstrap session recipe values, adds nullable selection/implementation metadata,
and seeds approved profile combinations with historical/unsupported choices disabled.
It is initialized for newly created ledgers only; existing ledgers require an explicit
reviewed maintenance migration with backup, valid-session drain, preflight and rollback.
Use the dedicated `watchtower-bootstrap-profile-migration.yml` only after review
and an authorized maintenance window. It refuses live bootstrap sessions, backs up
and verifies the old ledger, preserves all historical session rows, and checks the
additive schema. Read-only preflights block activation without the catalog.
This remains a draft and must not be deployed before independent review.

### Explicit Watchtower runner maintenance

The normal backend deployment continues to refuse an unmigrated ledger. The
separate `watchtower-enrollment-migrate.yml` manual workflow requires the
exact protected and CI-reviewed main SHA and an explicit `apply_migrations`
input. The Watchtower runner holds the existing deployment lock, checks
protected storage and readiness before stopping only the enrollment owner,
then rechecks readiness before executing the existing 001 and 002 Ansible
playbooks in order. Neither active bootstrap sessions nor pending lifecycle
operations are cancelled. Both verified SQL backups are retained, and
the enrollment owner is refreshed from the same reviewed revision only
after both schemas are current. A failure after a migration attempt must
be inspected using the retained backups; never replay or start incompatible
old code. Verify the actual migration job and service status before the
separate ordinary backend rollout; the workflow is not an automatic deploy.
