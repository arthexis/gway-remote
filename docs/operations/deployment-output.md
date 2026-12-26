# Installation output and durable state (#1207)

| Producer | Consumer and persistence decision |
| --- | --- |
| best_effort.execute (including explicit --all), manual_execute and locked installer verification | `attempt-<component>.json` is fsynced before invoking the installer. The exact log ID, component and full SHA identify the attempt. Scheduled scans never replay a started attempt. A new explicit installation can request the same approved SHA. The terminal mark records the outcome and sanitized failure reason. |
| installer_output | A pipe drains inherited stdout and stderr into a 64 KiB tail. Ordinary success needs no output file. A complete line beginning with fatal:, error: or Traceback ( triggers one early checkpoint, even if the installer recovers. A raised exception or catchable interruption saves the final tail if changed. |
| logs, diagnostics and mobile_deploy_follow | CLI lists receipt IDs and retained artifacts. A component lookup uses the exact current receipt, falling back to receipt text when output is absent. Mobile exposes only allowlisted milestones from the exact 8 KiB suffix. Legacy private files remain readable. |
| report_bundle, appliance-report and appliance-deploy | On-demand sanitized export keeps the original artifact basename under logs/. A success without output reports none in summary.md and still carries status and SHA in summary.json. Actions appends the summary, uploads the report for 14 days and deploy_failure_issues reads the exported file when present. |
| node_exec_worker, job_cleanup and Watchtower execution transport | The SQLite output BLOB (default 1 MiB), changed checkpoints, byte cursors, cancellation, command identity, cleanup and terminal receipts support disconnected reads and reboot reconciliation. Keep these intact. Never forward command output to journald. |
| mcp_deployment_broker and manual_deploy_async | Running, uncertain, cleanup and terminal records plus request ledgers support polling, deduplication and recovery. Broker subprocess descriptors use DEVNULL. Keep authoritative state. |
| systemd services, gateway and node_exec_protocol providers | Service streams inherit journal routing. Gateway rejection diagnostics and provider relay categories use stderr or syslog. No extra Python file handler needed. External nginx access logs and runner _diag are separate policies. |
| github_health_watch and github_health_publish | Survey history, alert transitions and freshness snapshot are consumed by the dashboard. Change-sensitive persistence is separate in #1228. |

## Explicit installation and concurrency

GitHub discovery and CI checks run outside the publication transaction.
Remote records transport attempts independently in atomic component files.
A read-only legacy attempts.json supplies entries until their first new attempt.
Each app remains responsible for activation and rollback. Remote can attest
only its invocation and verified return. The component transaction covers the
log, intent and returned evidence. Run installers in separate processes because
descriptor capture redirects process output. Revision and health checks remain
mandatory. An automatic scan abandons stale work if another
invocation changed its receipt while it was checking CI. Only a fresh
operator request may deliberately reinstall the same approved revision.
AgentOps discards pending work at each installation cut, including a
same-revision reinstall. Release rollback does not restore that work.

## Version transition

Drain every old publisher before enabling the new workflow. Mixed generations
can overwrite a release without seeing each other's attempts. A previous
global receipt is not proof under the component protocol. A fresh verified
return is required for observation. Do not retry an ambiguous publication
automatically. A rollback needs an offline transition of the complete publisher
and receipt reader set. A legacy reader cannot see new attempts. No existing
journal is rewritten during migration.

## Recovery and limits

Inspect with `gway-remote logs ocpp-csms --lines 40` or use
`journalctl SYSLOG_IDENTIFIER=gway-remote GWAY_ATTEMPT=<log-id>`.
The native datagram uses priority 3, component, revision, attempt ID, optional
numeric GitHub run ID and a sanitized single-line error capped at 500 characters.
A missing or busy journal cannot change the installation result.

Only new evidence under logs/failures/ rotates, up to four 0600 files per
component, 64 KiB each, plus a transient atomic replacement. The first partial
line is discarded on overflow. Legacy logs are untouched and exports still
read at most 2 MiB plus one overflow byte. Redaction covers common credential
forms. Keep private files private. An uncatchable kill or power loss can retain
only the started receipt and any completed checkpoint. There is no replay of
an installer or guarantee of arbitrary trailing stdout. A storage failure can
also leave only the receipt. Existing deployment authorization remains required.

## Isolated measurement

Against 1d5b92a6, run the success fixture in tests/core/test_installer_output.py
with the same locked attempt, temporary directory and mocked health and
notifications. Each descriptor emits 65,536 copies of the eight bytes
`routine\\n`. The baseline produced one 1,048,576-byte log and a final
216-byte attempts.json. The new path produced only the same size final
receipt, avoiding 1,048,576 logical log bytes and one file per such success.
Both versions still commit the started and terminal receipts. This comparison
excludes filesystem amplification, journal storage and hardware counters.
Physical passive observation requires separately authorized field work.
