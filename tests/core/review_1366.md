# Independent maintenance review for #1366

Reviewed 52636d91990b92ba900d38e3fcfab3d012930890 against
a403e8df8992ddaaa744abeda207e053083508e6. Hold maintenance pending
writer exclusion, safe recovery and verification of the installed owner.
This is an offline review of #1359 and #1361 compatibility. No real services,
deployments, credentials, enrollment records or nodes were used.

## Blocking findings

1. **A late writer can split the migration.** The shell acquires the deploy
   lock at scripts/watchtower-enrollment-maintenance.sh lines 28–29, stops
   the HTTP owner, then passes the quiescence flag to both plays at 73–82.
   Direct registration (gway_remote/cli/security.py around 180) and eligibility
   updates (watchtower_exec_eligibility.py around 38) open SQLite independently.
   The deployment lock does not exclude those paths. On a synthetic legacy
   fixture, after the last successful readiness read, a separate connection
   committed a future, unconsumed session with its invitation. Migration 001
   returned migrated, 002 deferred for a live session and ready() then rejected
   the partial state. Both backups remained. This is a controlled interleaving,
   not an observation about live writers. Require exclusion across both commits
   and recheck session and lifecycle conditions under the first write lock.
   Include the late-writer case in regression tests.

2. **The cleanup decision cannot prove compatibility.** Lines 52–73 restart
   the old owner on any failed second preflight when attempted is false.
   In a disposable shell with fake service commands, a second result of
   current caused stop, start, exit 1. An unknown schema or integrity failure
   takes the same branch. A TERM delivered during the mocked stop produced
   exit 143, stop only, because stopped=true had not yet executed. An injected
   failure after attempted=true correctly left the service stopped. Track stop
   intent before the call, reconcile actual service state and allow recovery
   only with positive evidence of the unchanged compatible old schema.
   Persist a recovery guard across abrupt termination and reboot. The service
   remains enabled for multi-user.target and the shell trap cannot guard boot.

3. **Current schema alone does not prove activation of the admitted SHA.**
   Lines 43–45 skip refresh entirely for a current ledger. The refresh play
   restarts only if the file copy or drop-in changes (lines 123–133), although
   maintenance has stopped the owner. With identical files this leads to an
   inactive check failure. After an interruption, an already running old owner
   plus current schemas can instead report success without checking its
   revision. Before claiming success verify the installed and running release,
   and ensure the maintenance-only activation starts the stopped owner after
   the schema and code checks even when the copy reports no changes.
   Check the effective unit ledger argument too. The three substring checks
   on systemctl cat do not establish that the service uses the inspected file.

## Additional readiness observation

On a migrated synthetic fixture, removing every catalog row still yielded
current. The catalog checker validates column names and primary key, not the
reviewed rows. This does not demonstrate an authorization grant. Profile
selection separately rejects unavailable entries. If current is intended to
certify usable installation profiles, check required identities and supported
recipe metadata while preserving intentional operator disablement.

## Evidence

The manual admission checks both actors, workflow ref, fixed repository and
branch, the explicit input, protected current main at admission, merged PR
and equal trees, latest successful PR CI, checkout SHA and run attempt.
The runner repeats the SHA check and checks a clean working tree and origin.
Admission binds a snapshot of main. It does not re-fetch main after queueing.
The two ordered migration plays check storage and inactivity independently.

Synthetic ordinary migration returned migrated twice, then current. Both
backups were mode 0600 and passed integrity_check and foreign_key_check.
Repeating both runners yielded already_current and no additional backups.
The pending-reset fixture was rejected. Existing tests also reject a live
session and reserved operation before any writes. The interrupt checks used
only the stop and cleanup fragment with fake commands and no executable
search path. No deployment playbook tasks ran.

Targeted Python 3.11.18, pytest 9.2.0 comparison with identical selectors:

| Revision | Tests passed | Subtests passed | Failed | Skipped |
| --- | ---: | ---: | ---: | ---: |
| a403e8d | 124 | 168 | 0 | 0 |
| 52636d9 | 129 | 172 | 0 | 0 |

All 124 prior JUnit IDs retained their outcomes. Five new tests passed.
The shell syntax, git diff whitespace check and Ansible syntax for 001,
002 and refresh passed. This was a targeted local run.

```sh
python -m pytest tests/core/test_*1359.py tests/bootstrap/test_bootstrap_profiles_1361.py tests/deployment/test_watchtower_enrollment*.py tests/deployment/test_watchtower_auto_deploy.py tests/deployment/test_operator_maintenance_lock_1083.py tests/deployment/test_{controller_scope,deploy_impact,deploy_workflow}.py tests/infrastructure/test_workflow_separation.py --tb=short -q
```

Sorted JUnit classname::name, tab, status and LF, SHA-256:

- Base `2dd6e9a7ed3709e69a0a61a099338031aec7d9cef56ff27a7fc0afa555794ab3`
- Candidate `cf6dd0688eff8b6bd16594520e228c7afd44d75a853e797321f5a98a2a786747`
