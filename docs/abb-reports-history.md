# Manual private Reports recovery on ABB

This is an owner-only main-branch workflow on the existing ABB runner. Never
dispatch a PR checkout. No SSH, service changes, new permissions or artifact
upload are part of this workflow. Keep the runner's private state outside its
checkout under /home/ubuntu/.local/state/abb-reports-history (0700, files 0600).

1. Check production health, disk headroom, lineage and change window. Dispatch
   abb-reports-history.yml with backup only. It creates RUN_ID-ATTEMPT, checks
   integrity, restores into a separate file, compares hashes and pins the
   lineage sidecar. Require a successful run and verified.json. SQLite online
   backup can restart on concurrent writes. Timeout means stop, inspect private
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

## Explicit offline DELETE option

For installations where concurrent writes starve online backup, use the
existing workflow with offline_delete=true for backup and import only. These
are separate owner-approved outages with ordinary Reports operation between
them. Do not use journal-transition workflows or change SQLite mode. No action
is dispatched by this change. Do not rerun a dispatch with an uncertain result.

The allowlist is collector, ingest, dashboard, dashboard-admin, dashboard-audi
and lcd-hook under ocpp-reports. The Reports reader helper follows ingest via
its existing PartOf and Requires relationships. CSMS must keep its original
PID. No wildcard, fixture, remote forwarder or CSMS service is stopped.
The runner must already be authorized to issue the fixed stop/start and arm
a transient systemd start-only rescue timer. Never grant access in the job.
Failure to arm the rescue prevents a stop. The ordinary finally block starts
the units and verifies them before disarming the timer. On a runner loss the
timer requests start after 135 seconds for capture or 255 seconds for import.
These bounds cover start requests, not service readiness or stalled kernel I/O.

1. Confirm the exact allowlist, no outside writers, healthy forwarders, free
   space and current cursors. Use backup with offline_delete=true. Capture
   budget 120 seconds including shutdown. Services resume before full integrity
   checks, independent restore and digest verification. Require a successful
   receipt and normal catch-up before the existing exact Reports deployment.
2. After deployment, run preview online with that backup key. Review only
   aggregate counts and the private plan. Confirm a quiet handover interval.
3. Dispatch import once with offline_delete=true, the exact active SHA, backup
   key and reviewed digest. The import window has 240 seconds including stop
   and a 30 second verification reserve. Offline preview must agree. The
   installed importer takes its own fresh backup. Both linked CSV profiles
   must match the authorized baseline, positive count, energy and empty
   imported RFID. A known successful import with a CSV mismatch triggers a
   batch-only reversal. An uncertain command result requires private ledger
   reconciliation before further action.
4. After restart verify service health, dashboard downloads, stable bindings
   and per-source monotonic progress through the next retry interval. Expect
   transient failures and bounded forwarder backoff up to five minutes.
   Check live ingestion for gaps. Do not reset or manually overwrite cursors.
   If a known batch needs undoing, use the existing explicit rollback with
   original preview. Never replace the live database with an older snapshot.
