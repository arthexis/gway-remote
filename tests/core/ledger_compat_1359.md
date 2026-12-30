# Watchtower SQLite compatibility (#1359)

Baseline 1fcf63001d9e90bec66972c1f8acbddd9c05d0cd. Run
`python -B -m unittest tests.core.test_ledger_compat_1359 -v`.
All identities are synthetic. No bootstrap flow or transport runs.

## Traceability

Numbers are start lines of Python string constants on the baseline. Count a
multi-table statement once. AST search matched FROM, INTO, JOIN, UPDATE,
REFERENCES or EXISTS followed by devices or host_identities, excluding the
separate mobile token store. Line tracing of the initial seven tests reached 23
statement literals. Two additional schema constants are exercised by database
creation. Line hits alone do not prove every branch or dynamic SQL path.

| Module | Lines | Test suffix or pending case |
|---|---|---|
| watchtower_enrollment_ledger | 55 | optional_foreign_keys, fresh Ledger in every fixture |
| | 678 688 691 720 | optional_policy |
| | 764 945 | reopen_backup_and_history |
| | 1016 | bindings |
| watchtower_adopt | 103 104 124 | bindings |
| watchtower_attest | 53 57 62 83 | bindings |
| node_inspection | 35 48 60 | bindings |
| node_registry_inventory | 172 180 | inventory |
| watchtower_exec_eligibility | 17 40 44 | optional_policy and optional_foreign_keys |
| node_reachability | 23 | reachability |
| managed_satellite | 153 | transport_lookup, stop before configuration read |
| watchtower_enrollment_ledger | 218 | Pending fresh-only rejection for occupied name |
| | 313 | Pending collector association to committed operation |
| | 437 448 451 461 462 | reset_journal_and_scoped_cleanup |
| | 471 508 | Pending profile-specific session joins, mismatched identity rejection |
| | 566 573 595 | Pending completion with missing or inconsistent binding |
| | 818 822 833 839 843 | Pending reservation, conflict, duplicate and host association |
| | 882 887 905 | Pending repair preserving peer and existing identity |
| | 923 924 931 932 | advance_only_changes_pending_operation |
| | 974 978 994 | Pending rotation preserving device and audit trail |
| watchtower_attest | 159 162 165 | Pending verified rotation and duplicate refusal |

Two additional baseline tests cover nine more statement sites (437–462 and
923–932). The reset test also exercises the dynamic SELECT at 396–400 for
devices and host_identities. With an optional hold, optional_policy exercises
the third lookup for execution_eligibility. This dynamic query is outside the
55 literals.

**Pending journal hazard.** At 448–458 finish_reset compares entire rows to
prior_state JSON. Added IDs will change equality for a reset begun before
migration. Test rejection before maintenance or safe completion after it.
Keep the journal byte-for-byte intact and detect any unrelated identity change.

## Migration review gates

Freeze an old fixture independently of the changed initializer. Compare all
legacy columns by name and multiplicity before and after the actual versioned
SQL, including ambiguous historical rows. Repeat without the optional policy
table and with explicit holds. Check both foreign keys to devices, the session
reference to invitations, uniqueness, non-null distinct primary identities
stable across normal updates and maintenance retries, and the same API results.
Check fresh schema parity. Opening a ledger must not apply maintenance.

Exercise the gated deployment path on disposable files only. Reject unexpected
schema/version before writing. Inject failure during reconstruction, check
rollback, schema marker, integrity and release gating, and restore a verified
backup. Repeat after success and compare all rows including new IDs. The
baseline backup test only demonstrates the fixture recovery procedure.
Re-audit dynamic statements and independently review the exact PR and CI.

## Fixture separation

The legacy SQL snapshot in tests/support is pinned to the baseline. It must
stay independent of SCHEMA. The two source variants contain different peer,
host and policy populations and deliberately unrelated history. For each,
capture projection(db), close the writer, run the actual maintenance entry
point, then call assert_migrated(case, db, before) and compare its returned
mapping on retry. That checker requires the proposed new primary keys,
unique non-null labels, intact projections and exact ID-to-label associations.
The runner tests in test_enrollment_migration_1359.py use this checker.

Current consumer fixtures use the production SCHEMA. The test-only row
builders accept exactly the two known primary-key pairs to run the same
assertions on both revisions. Neither the frozen fixture nor the migration
checker uses that selection logic. The WAL test now executes its intended
database and WAL comparisons, formerly inside a comment with literal escapes.

## Candidate c09a389e2b9183c32efe4e3a51076b9c042fa918

Run both test modules with `python -m pytest tests/core/test_*1359.py -v`.
The pending journal concern is addressed by refusing migration for pending
resets or reserved, config_written and runtime_applied operations. Test both
optional-table variants across rebuild, rollback after DROP, retry, and
restore to a separate SQLite file. The unexpected-column case is intentionally
red on this revision. An unrecognized source column must not be discarded.

## Candidate 4d26eebce1c3c7314fa87f9f03ebc3847ebe9cf7

The extra-column regression above passes, including a virtual generated
column. Explicit local indexes and triggers are refused. An inline UNIQUE
constraint on devices.operation_id is still silently lost. Its SQLite
autoindex has NULL sql in sqlite_master. The new inline constraint test
requires refusal without modifying the source.

The deployment order test checks the tagged read-only play before the MCP
transaction and the untagged refresh after activation. Older tests that
locate the first occurrence of the refresh filename remain unchanged.

## Candidate dacf46d29195dbcd45a1eb02a3e0750c0ad35813

The previous inline UNIQUE case now passes. Source drift checks also cover
inline CHECK, DEFAULT and REFERENCES clauses. The dedicated read-only play
runs before the MCP transaction. The refresh remains after activation. All
three original deployment order tests are unchanged. Run the isolated tests
with `python -m pytest tests/core/test_*1359.py -q`.

An independent negative control on a nominally current database still finds
a gap. Create an empty database from the new SCHEMA with only the first
`device TEXT NOT NULL UNIQUE` replaced by `device TEXT NOT NULL`. The unique
indexes on devices now cover only public_key and address. The read-only
check still returns current, which allows the Ansible preflight to pass.
At this revision _schema_state verifies the current column names, primary
keys and child links without verifying unique logical names. This case
concerns a nonconforming target, not the normal output of the migration.
