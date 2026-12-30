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
then rechecks readiness. The individual 001 and 002 SQL files and migration
playbooks remain separate; the narrow release maintenance executes their
existing transactional steps in a single SQLite write transaction on the same
ledger, with one verified pre-release backup. This closes the inter-migration
writer window, and a failure rolls back both. Active bootstrap sessions and
pending lifecycle operations are never cancelled. The owner is refreshed and
started only after both schemas are current and the installed package matches
the reviewed revision. Before stopping it, maintenance installs a persistent,
root-owned, self-blocking systemd drop-in with a condition that prevents owner
start on reboot while the fence exists. A pre-existing fence refuses admission.
Only after verifying the new package, launcher, schema and inactive owner does
maintenance remove the fence, reload systemd and start the service. An abrupt
interruption after the SQLite commit cannot start the older owner. Recovery starts the previous owner exclusively when
the original schema is proven intact and neither migration nor refresh has been attempted. Otherwise stop
and review the retained backup; never replay or start incompatible old code. Verify the actual migration job and service status before the
separate ordinary backend rollout; the workflow is not an automatic deploy.

### Source shape inspection (#1368)

For the first rollout, dispatch the existing maintenance workflow with
`inspect_schema=true`, `apply_migrations=false` and the exact reviewed main
SHA. The admitted read-only job returns known column names, unknown-column
count, schema-only SHA-256 fingerprints, readiness, package/owner metadata and
fence availability. It never prints enrollment row values, raw DDL or credentials,
stops services, creates backups, or writes to SQLite. Do not apply on an
unrecognized report or an unexplained installed-package inventory difference.

A legacy source matching the pre-Windows 13-column definitions and original
PK/UNIQUE/FK metadata emitted by 8463712 may need
`000_pre_windows_bootstrap_session.sql`, the historical nullable
`windows_public_key TEXT` addition. It runs only for that exact recognized
source inside the same protected release transaction before 001 and 002;
the original backup retains the older schema. A 14-column legacy source skips
000. Unknown or partial schemas still fail closed. A separate observed
inspection and review of its source evidence precede the apply dispatch.
