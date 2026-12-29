# Manual private Reports recovery on ABB

This is an owner-only main-branch workflow on the existing ABB runner. Never
dispatch a PR checkout. No SSH, service changes, new permissions or artifact
upload are part of this workflow. Keep the runner's private state outside its
checkout under /home/ubuntu/.local/state/abb-reports-history (0700, files 0600).

1. Check production health, disk headroom, lineage and change window. Dispatch
   abb-reports-history.yml with backup only. It creates RUN_ID-ATTEMPT, checks
   integrity, restores into a separate file, compares hashes and pins the
   lineage sidecar. Require a successful run and verified.json. This operation requires an existing WAL database.
   It refuses rollback journals without changing journal mode. Timeout means stop, inspect private
   state and leave services running. Never promote an incomplete backup.
2. After separate Reports review and merge, dispatch Reports ci.yml on main.
   Require the latest successful workflow_dispatch for the exact main commit.
   Use ocpp-abb-deploy.yml with repository ocpp-reports, mode preview and blank
   revision, then deploy with expected_reports_sha set to that main SHA.
   Check current release, dashboards, collector, ingestion and CSMS continuity.
3. Under stage/ provision only the verified minimized derivative and attested
   manifest per the Reports history guide. The dedicated stage owns its token
   hash. Private request.json carries sha256, counts (matched, new, held) and
   new_energy_wh from the independently approved reconciliation. Freeze stage
   and lineage. Dispatch preview with backup_run and expected_reports_sha.
   Inspect the private RUN_ID-ATTEMPT.receipt, including every overlap warning.
4. Within two hours of backup verification, dispatch import once with the
   same inputs and reviewed preview_digest. The installed importer takes a
   second backup and validates scoped evidence under its bounded writer lock.
   Inspect private receipts, both scoped CSV profiles and totals, zero evidence,
   source bindings, cursor continuity and service health. On an uncertain
   result check the batch ledger before taking any further action.
5. For reversal use rollback on the same active release with the same stage,
   backup_run and original preview_digest. Verify CSV and service health
   again. Revert application separately through approved release controls.
   Never restore a snapshot over newer producer rows. Keep all copies and
   receipts private through acceptance and follow owner retention policy.

For history operations the hosted admission job checks the exact backup
run ID and attempt in GitHub Actions. It requires this workflow, the backup
title, owner dispatch on the same main SHA, a successful conclusion and a
completed successful maintenance job labelled ocpp-abb-1. The private receipt
must independently match the attempt and revision. Keep the reviewed GWay
revision fixed throughout the window. Recheck both snapshot and restore
hashes before use. Never substitute a PR check for a successful backup.

## Snapshot conditions

The runner opens SQLite read-only, fixes the read transaction with a schema
read, and checks WAL before the first backup step. Each 1 MiB step checks the
20-minute limit, 512 MiB absolute WAL ceiling, free space for remaining pages
plus the restore and a 1 GiB reserve, and monotonic page progress. A fixed
reader may prevent checkpoint recycling. The reader closes before both full
integrity checks, the independent restore and SHA comparison. Progress output
contains only page counts, busy events and WAL bytes. The overall job timeout
still applies. Failed attempts retain private diagnostics and no valid receipt.

A live DELETE-mode source is not eligible. Do not pin a long read transaction
there: it can hold up commits and subsequently readers. A change to WAL needs
a separately approved maintenance operation, validation of all writer and
reader compatibility, local filesystem locking, shared database-directory
permissions for WAL/SHM, a checkpoint and rollback plan, and an exclusive
transition window. Another option is an approved infrastructure snapshot
restored and SQLite-recovered on an isolated host with the matching rollback
journal. That is a different recovery route and cannot supply this workflow's
receipt. Do not stop services or switch journal modes in this workflow.
