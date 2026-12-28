# Watchtower supervised runtime recovery

PR #1103 supersedes the timer approach in #1038. It uses the existing
preflight and preparation compensation described in #1032. #1039 remains
pending explicit designation of a disposable staging environment.

## Ownership and sequence

On an already provisioned Watchtower, `deploy.sh` holds the ordinary
operator's deployment lock while Ansible checks the root-owned operator
binding and installs the recovery helpers. The binding names an account.
The account database determines the lock path. The controller closes its
descriptor before asking systemd to start the bounded local transaction.

The transient service runs as that operator, takes the existing lock again,
refuses a pending journal, checks out the requested commit in a private
temporary directory and runs the Watchtower Ansible playbook. Ansible
stages the immutable release, supplies its correlation ID as the transition
token and retains responsibility for activation, health checks and rescue.
The controller waits for the service and checks the source and runtime
revisions under the lock before continuing normal convergence. A lost
acknowledgement never triggers an automatic replay.

The service has a 900 second runtime limit and a 30 second stop limit.
Stop and failure events request the same journal-conditioned oneshot.
It is also ordered after the gateway and OAuth link at boot. There is no
recurring timer. The recovery process has 240 seconds to obtain evidence
and reconcile. Contention fails immediately. An unresolved journal blocks
new convergence and requires investigation.

## Recovery invariants

The deployment lock precedes the runtime transition lock. The gate helper
runs as the existing gateway account and inherits the read-only lock
descriptor. A surviving helper therefore excludes recovery. Automatic
reconciliation requires a supervised Watchtower journal. Legacy journals
remain available through the explicit operator recovery procedures.

| Journal phase | Permitted recovery |
| --- | --- |
| Prepared | Prove the original pointer, releases, units, processes and loopback health. Compensate only same-token fences with exact membership. |
| Compatible | Verify compatibility and absence of a primary fence. If the original pointer and unit bytes are already selected, verify both live services and archive without restarting. Otherwise restore the original runtime without freezing or thawing admission. |
| Frozen | Require the owned gate and drain evidence. Restore the previous pointer and unit bytes, restart both services and verify health before thaw. |
| Verified | Recheck the selected revision and service evidence. Complete a pending owned thaw or confirm release without restarting or reacquiring a fence. |

The local stager archives exact journal bytes under their SHA-256 in
`.runtime-preparation-receipts` for compensated preparations or
`.runtime-transition-receipts` for verified selections. These private files
contain ownership material and must remain private. Existing deployment
diagnostics and request history are preserved. A failed verification leaves
the journal for review or a later authorized reconciliation.

## Pending journal during reviewed deployment

The normal installer stages the reviewed recovery helper under the existing
deployment lock. On a pending journal it releases that descriptor and starts
the existing journal-conditioned unit synchronously. The unit takes the
deployment and runtime locks and applies the phase-specific checks above.
For a rollback it also retains the exact pre-rollback journal under its digest
in the private .runtime-recovery-receipts directory. The existing completion
and preparation archives still record the disposition.

The installer resumes only after successful recovery, reacquiring the same
lock inode, observing a clear journal and rechecking the reviewed publication.
In the parallel lane, a changed runtime selection requires a new plan.
Failure reports fixed checkpoints for the recovery invocation when available.
Inspect the private recovery service log and retained journal through the
authorized operator console. Do not retry an interrupted deployment.

## Inspect a retained Watchtower transition

Dispatch Deploy GWay Remote backend with mode inspect and the exact reviewed
current main SHA. Hosted admission verifies the same PR and CI evidence as a
deployment and disables both deployment lanes. The inspection runs only on
the dedicated Watchtower runner. It acquires existing locks without creating
them and never starts the recovery unit or opens a transition.

Read the fixed JSON fields from the inspection step. The journal correlation
is the SHA-256 of the private token. Stage results include the active pointer,
journal selection, manifests, units, service processes, loopback health and
matching fence ownership. This is observational evidence. An unavailable
fence or blocked lock cannot establish a clear gate. The last invocation's
fixed error vocabulary omits raw journal messages and tokens.

Inspection also projects failed task labels from the last supervised
deployment invocation. Labels must match static names in the reviewed
Watchtower playbook tree. Dynamic or unfamiliar labels are omitted. The
report preserves failure order, including failures before Ansible rescue took
over, with bounded error codes. When the journal is absent, inspection can
independently attest the active revision from the selected immutable files,
both running processes and loopback health.

If the inspected compatible journal still selects the healthy original
runtime, mode finish-original takes its recovery_correlation from the
inspection report. It runs only on Watchtower and uses the same exact
revision and CI authorization. Under the existing locks, the stager checks
the correlation, previous pointer, unit bytes, manifests, processes, health
and absence of a fence. Any disagreement blocks the action. This mode never
restarts services, switches the release or deploys to either host.

## Validation boundary

GitHub CI runs the focused tests on the exact PR commit. A disposable
systemd fixture exercises the pinned Ansible handoff, lock contention,
controller exit, SIGKILL, runtime timeout, explicit stop, interrupted
rollback, a simulated boot with lost thaw acknowledgement and repeated
reconciliation. It uses local SQLite state and synthetic service units.
Host process checks, HTTP, service restarts and diagnostic writes are
substituted during fault injection. A conditioned start simulates boot.

Before operational acceptance, #1039 requires a separate authorized
disposable environment to verify actual service identities, loopback
responses, boot ordering and end-to-end admission. No production host,
ledger or credential is part of the CI procedure.
