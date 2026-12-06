# GWay Actions runner watchdog

Issue #964 exposed an online, idle runner with a matching job queued for
33 minutes. The cause was not established. This watchdog detects the symptom
and preserves evidence before any manual recovery; it cannot restart a runner.

The managed systemd timer runs independently of GitHub Actions on **gway-001
only**. Every minute it checks unassigned jobs for `arthexis/gway-remote`
requesting exactly `self-hosted`, `Linux`, `ARM64`, and `gway-001`. A job must
be at least five minutes old and observed in two separate samples while GitHub
reports the runner online and idle and the local service is active with a
listener and no worker. Offline, busy, label mismatch, unknown and unavailable
are separate from stalls. Failed API reads never constitute healthy evidence.

At detection, the journal records the job/run IDs, elapsed queue time, current
local runner state, and timestamps of visible listener events (last job start,
connection, listening, and connection errors). It excludes raw messages and
does not infer polling from the absence of an error. Only one warning is queued
in the existing GWay activity feed per job, using a stable event ID. Delivery
depends on the existing feed flusher. The watchdog logs resolution when the
job is assigned or otherwise exits the queue. It never queues canary runs,
restarts services, or uses sudo.

The role uses the existing private GitHub Health environment file. A
repository-scoped fine-grained token needs **Actions: read** for runs/jobs and
**Administration: read** for the repository runner list. No write scope or
new credential is provisioned. If the file is absent or the permissions
preflight fails, the timer stays disabled; the transient preflight reports a
sanitized status or HTTP code. Do not broaden an existing token just to
silence a failed preflight.

Check `systemctl status gway-runner-watchdog.timer` and
`journalctl -u gway-runner-watchdog.service` on 001. Roll back monitoring alone
with `systemctl disable --now gway-runner-watchdog.timer` under the usual
operator authority. Leave the runner itself running.
