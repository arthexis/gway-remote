# Backend deployment order

Merging a reviewed PR does not deploy. CI remains automatic. To request an
ordinary backend release, dispatch the existing workflow from protected main
with the exact full reviewed SHA:

```sh
gh workflow run deploy-backend.yml --ref main -f revision="$APPROVED_SHA"
```

The hosted job checks operator identity, protected main, the immutable commit
and its merged PR's exact source tree and successful PR CI **once**. The
self-hosted jobs check the admitted revision and workflow attempt, never
requery a moving branch or hosted CI. If main advances before admission, the
request fails closed and the operator selects a new reviewed revision. Once
admitted, the exact revision remains authoritative.

Manual releases can group multiple merges. Because there is no automatic
push predecessor, the planner uses sequential execution: 001 first, then
Watchtower only after successful 001 installation. Joint verification is
required for either release to be called complete. The dedicated Watchtower
runner remains the sole ordinary installer transport; independent read-only
SSH verification remains unchanged. Historical push-based receipts and the
previous compatibility planner remain inspectable, not new deploy triggers.

Both targets own their installation and rollback. Inside the local
transaction each accepts the same SHA or a descendant of its active
revision. The controller also checks the previous publication receipt.
Watchtower checks after the supervisor takes over. Missing ancestry or
a divergent release fails closed. Recovery of an interrupted transaction
remains local. A failed joint check does not undo a newer deployment.

All operator paths validate the same effective-account deployment lock and
revalidate the original inode after supervisor handoff. Both the operator
wrapper and the manually admitted installer source the same
Watchtower MCP transaction function in the shell holding descriptor 9.
It prepares the supervisor under the ordinary lock, closes that descriptor
while systemd owns the transaction, then reacquires the lock. The remaining
Watchtower playbooks run only after the selected revision matches and the
journal is clear. Pending preparations require recovery before another
release can proceed. The release path never requests automatic supersession.

MCP staging imports its artifact helper without writing bytecode: the
supervisor's detached checkout belongs to the operator, while staging runs
as root. A failed supervised transaction reports only allowlisted phase
markers scoped to that attempt from the systemd journal, never raw Ansible
output or exception text. A last phase of `cleanup` means Ansible returned
successfully but checkout cleanup or the subsequent phase did not complete;
verify the current revision and recovery journal before retrying. The phase
markers are diagnostic, not a successful deployment receipt.

## Deployment authority and retries

GitHub Actions is the exclusive ordinary production deployment authority. Launch
the existing workflow manually as shown above. Independent requests can overlap. Existing installer locks and recovery journals remain authoritative. The hosted admission binds the exact reviewed SHA to the workflow attempt;
local installers and recovery checks retain their existing authorization,
locking and health gates. The Watchtower installer copies the admitted, clean runner checkout locally
into its disposable transaction tree, instead of cloning the current main tip.
Existing root-side supervised exact-revision and manifest checks remain. Reuse existing
verified controller receipts and idempotent Watchtower convergence.
An active MCP revision alone does not prove that all follow-on playbooks completed.
Joint acceptance independently checks both target revisions and service health.

The hosted execution summary runs after all deployment jobs, including failed or
skipped jobs. It reports the target SHA, selected mode, baseline evidence and
individual job outcomes without accessing either production host. A baseline
not evaluated by the planner is reported as not-checked.

## Historical push impact classification

Previous automatic deployment classified Android-only and offline recovery
inputs to avoid unnecessary installations. This code remains for historical
diagnosis; there is no backend deployment on a push, regardless of its paths.
A deliberate operator request deploys both backend targets with the same gates.
No skip or lack of a deployment proves recovery of an earlier interrupted run.

## Operator entrypoint

`deploy.sh` delegates argument validation, Ansible version checks, ordinary
profile selection, installed-byte and CLI/worker verification, and atomic hint
publication to `gway_remote/deploy_entrypoint.py`. It retains the existing
shell-owned descriptor 9, mode dispatch, Ansible orchestration and supervised
Watchtower handoff. Preview and stage-only modes cannot enter the ordinary
Watchtower path. The worker import is isolated from the checkout and depends
on an explicit protected executor identity. The local deployed-commit hint
is not a protected controller receipt or a guarantee of authenticated service
health; managed deployment still verifies and records those independently.

The [Ansible deployment profiles](../ansible-deployment-profiles.md) describe
the common CLI, managed receiver, controller, Watchtower and ABB entrypoints
and their preflight, activation and verification boundaries.

## Confirm a skipped backend push

Run `python3 scripts/reconcile-backend-runs.py --check-skip RUN_ID` from
a reviewed checkout with authenticated GitHub CLI. Two read-only GitHub
requests check the completed main push and its attempt-specific jobs.
Exit 0 with `backend_jobs_skipped` requires successful hosted admission
and summary steps and all six remaining jobs skipped without steps.
Reruns, changed job sets, partial installations and incomplete evidence
return unresolved (exit 1). Inspect those attempts separately.

This checks job outcomes only. For the classifier decision read the
admission log. Exclude skips from rollout measurements. They cannot
verify a host, establish current health or reconcile a previous failure.
The standalone operator script and its tests can ship independently.

## Reconcile a superseded backend run

Historical runs before hosted-only admission stopped verification if main
advanced between installation and joint verification. Their summary recorded
the observed main revision. New runs independently verify the admitted
installation rather than treating branch movement as a verification failure.
A failed or malformed branch lookup cannot establish supersession. Preserve
the failed run and its receipts. Never rerun a stale installer to obtain a
green result.

From a reviewed checkout with an authenticated GitHub CLI, use
`python3 scripts/reconcile-backend-runs.py PREVIOUS_RUN_ID SUCCESSOR_RUN_ID`.
Choose the original deployment and a later backend push that includes it.
The command uses up to five read-only GitHub requests. It never contacts a
node, triggers a workflow or changes an existing run.

A verified_successor report requires successful installations on both hosts
in both runs, a failed pre-check and skipped verification script in the
original, a later successful joint verification and proven descendant
history. This reports evidence for the successor only. Historical guard
failures alone cannot distinguish branch movement from an API outage.
A skipped, node-only, unrelated, partially rerun or incomplete successor
may leave the result unresolved. Check individual jobs and local recovery
journals through authorized operator procedures before considering any
further action. A historical success does not establish current fleet health.

## Inspect interrupted activation

After a failed or cancelled backend push finishes, run
`python3 scripts/reconcile-backend-runs.py --inspect RUN_ID` from a reviewed
checkout with authenticated GitHub CLI. This also works when cancellation
prevented the hosted summary from running. It makes at most two GET requests
and always exits 1 (unresolved). A missing job, incomplete page, wrong branch
or inconsistent attempt can leave only generic guidance.

Read the job and script outcomes separately. A skipped script is evidence
only for that attempt. A successful script followed by job failure may have
already installed a release. Unknown, failed or cancelled steps cannot prove
whether activation or rollback took effect. Review both lanes if both have
evidence. For reruns, inspect earlier attempts as well.

To inspect a failed attempt after a successful retry, run
`python3 scripts/reconcile-backend-runs.py --inspect RUN_ID --attempt 1`
with the desired positive attempt number. This reads the attempt and its
jobs directly. Missing or inconsistent attempt numbers leave the result
unresolved. It never falls back to the latest job list. A successful retry
does not establish what happened during the interruption. Compare the
reported attempt with the current host receipts before taking action.
The option is unavailable for skip checks and successor reconciliation.

For an interrupted installer or verification job, the Actions summary
includes the attempt number in the inspection command. Use that command
even if a later retry has already finished. If the number is unavailable
or malformed, the summary omits the command. Confirm the attempt in
Actions before inspecting it. Cancellation can prevent the summary
from running.

- On 001 compare the protected controller receipt, active isolated MCP
  revision and health. The receipt can precede isolated MCP convergence.
- On Watchtower check the local supervisor, pending journal, retained claims,
  active revision and follow-on playbooks independently of 001. A runner
  cancellation can leave supervised work running. Preserve locks and claims.
- Compare admission, current main and joint verification. Never replay an
  uncertain operation, clear a journal or infer rollback from Actions alone.
  Escalate discrepancies for separately authorized recovery. A later green
  run cannot resolve an interrupted installer through the two-run check.

## Controller rollback evidence

While holding the deployment lock, the 001 installer captures the existing
executable's digest, owner, group and permission bits. It checks the backup
against that digest before installation and again before restoration. A
mismatch stops the operation. A claimed no-op must preserve the original
bytes and metadata across authenticated health verification.

If the installer explicitly skips and the probe fails, the controller checks
the executable again. When both snapshots match the original, the deployment
fails without reinstalling the same file, restarting the API or publishing
a new receipt. The previous receipt describes historical success only.
Inspect service health and authentication before considering recovery.
Drift or inability to verify the executable keeps rollback armed. A failed
installer or a real activation still follows the ordinary rollback path.

After restoration the installer checks the original bytes and metadata
before restarting the API and again after active service and authenticated
health checks. Only then can it report `rollback-verified`. The deployment
still fails. A failed verification requires operator inspection before any
further action. Do not assume a restart occurred or a backup is retained.

This evidence covers the controller executable and API. Check isolated MCP,
the receiver package, Watchtower and joint acceptance independently.

## Measure the controller API handoff

In the 001 installer log, each `controller_api_check` line contains a JSON
object with `phase`, `healthy` and monotonic `elapsed_ms`. For activation
and rollback the timer starts immediately before requesting the restart
and ends after the active check and authenticated health probe, including
retries, or at the first unhandled failure. A noop measures only the probe.

Group samples by run, attempt and phase. Report successful activation
durations separately from failed attempts, rollback and noop. Exclude missing
or null times and report the count excluded. Never assume a missing line
means zero downtime. The interval includes service manager and probe latency.
It does not measure the actual outage or cover isolated MCP and Watchtower.
File verification, receipt publication and joint acceptance remain separate.

Use `service_ms` for restart through the active check and `probe_ms` for
the authenticated probe including retry waits. Each interval rounds down
independently to milliseconds. A noop has no service interval. A service
failure before probing has no probe interval. Missing clock readings leave
affected intervals null. The built-in probe reports `probe_attempts` on
success, counting the initial request. Use `scheduled_wait_ms` for the
requested sleep budget, excluding network and scheduler latency. Null means
unavailable. Before P3.7 each retry scheduled one second.

For the default 15 attempts, a refused connection during the first eight
attempts schedules a half-second pause. Other early failures retain the
one-second pause. The final four waits share the saved time equally, up to
two seconds per wait. This preserves the 14-second total sleep budget and
the two-second request timeout. Fast startups can be detected sooner.
Late startups can take longer to detect. Compare healthy samples at similar
load and report the phase, attempt count and scheduled wait alongside timing.

## Isolated MCP release integrity on 001

After checking the process and HTTP endpoint, the local stager verifies the
selected release again against the manifest digest captured before startup.
A same-revision check repeats verification without restarting the service.
After the final manifest check it reads service state again and requires
the same active PID, zero control PID, unchanged selection and no pending
transition. If any check fails, inspect the service, selection and journal.
This path never clears a new journal or moves either release pointer.
If activation fails, the stager stops the candidate and verifies the previous
release before switching back and again after its service checks. If that
proof fails, the service may be stopped and the transition journal remains.
Inspect the selected revision and both releases before authorizing recovery.
Never clear the journal or delete unexpected files to force convergence.

On 001, initial activation and recovery check the previous release digest,
stable active PID, zero control PID, selected target and prepared journal
before updating the previous link. If this final check fails, inspect both
releases and the service before proceeding. The candidate may still be
running. A changed selection or journal also blocks recording rollback
after a failed probe. After either stop, a mismatch blocks the pointer
switch and the service may remain stopped. Preserve the observed journal.

If an authorized repeat on 001 finds a prepared local journal with the
target already selected and running, it verifies the pinned process and
HTTP health without another stop or start. Both manifest digests must
match before and after probing. The service PID, pointer and journal must
remain stable before publishing the previous link and clearing the journal.
An inactive target with zero main and control PIDs follows ordinary
activation. An ambiguous service state or failed active proof stops
reconciliation for operator inspection. Preserve the journal and inspect
both releases and service state before any further action.

On activation failure, 001 records `local_rollback` before attempting
the compensating stop. If interrupted, an authorized repeat for the same
target can only recover the previous revision. A fully stopped service
can start on the verified previous release. An already running original
must prove its pinned launcher, HTTP health, stable PID and unchanged
manifest, selection and journal. An active candidate or ambiguous state
requires operator inspection. Watchtower rejects this local-only phase.

Immediate restoration and interrupted recovery both require a stable
active PID, no control process, the original selection and digest, and
the same rollback journal before cleanup. Only immediate restoration
allows the legacy launcher alias. If evidence changes, inspect the
service and journal before any further action.

Even after successful recovery the command exits with an error reporting
`local rollback verified, candidate deployment failed`. Preserve the
failed deployment record. Never use a repeat to obtain a green run.
If recording the rollback fails, compensation stops before the service
change. Older or unwritten rollback decisions leave no direction in a
prepared journal. Inspect the original run and service evidence before
deciding how to recover them.

A file-set mismatch reports counts of extra files, missing files and extra
files ending in `.pyc`. The last count is a subset of extras and does not
identify the writer. Preserve evidence for operator review. These checks
do not change Watchtower admission or coordination claims.

## Watchtower verification before reopening admission

During supervised finish, the stager checks both recorded manifests and the
selected pointer again after HTTP and process checks. This also applies when
resuming an already verified selection. Prepared recovery repeats its original
pointer, manifest and unit checks after HTTP health and before invoking the
ownership helper. An integrity failure at these checks leaves the journal in
place and prevents this path from thawing admission or archiving success.

Inspect the retained phase, both releases and existing claims independently.
A retained journal alone cannot establish whether admission is frozen. A
compatible transition may have acquired no fence, and an earlier thaw may
have completed without acknowledgement. Preserve quarantine and receipts.

## Watchtower integrity after follow-on playbooks

The manually admitted installer holds the ordinary deployment lock and reads the
root-owned runtime as the existing unprivileged operator. It verifies the
selected release immediately after supervised handoff and again after the
follow-on playbooks and OAuth check. Both checks require a clear journal,
the requested pointer and an exact manifest and file set. The manifest
digest must remain unchanged. The installer uses isolated Python with
bytecode writes disabled and does not import the deployed services.

Look for `watchtower_manifest_verified=SHA` before the final revision
marker. A failed check stops publication of deployment success. The prior
supervised transaction may already have committed. Preserve its receipts
and any unexpected files. Inspect the journal, pointer and manifests before
considering separately authorized recovery. The check does not roll back
follow-on playbooks or prove continuous integrity between observations.

The shared runtime verifier reports `immutable release manifest missing`
when the selected release lacks a manifest and `immutable release manifest invalid`
for decoding failures or duplicate JSON keys, including repeated file names
in the digest map. Preserve the release and journal for inspection. Compare
with the reviewed build and recorded digest before recovery. Never rewrite
the manifest in place or choose between conflicting values. Verification
still binds the original bytes, including whitespace.

## Avoid bytecode in immutable MCP releases

Prefer the pinned release launcher, which disables bytecode before importing
service modules. For authorized diagnostics that must import directly, use
`/usr/bin/python3 -I -B` and select only the verified release explicitly.
Isolated mode ignores Python environment settings, including
`PYTHONDONTWRITEBYTECODE`. The fleet LCD unit uses `-B` alone because it
requires its configured `PYTHONPATH`. Keep the private enrollment tree
separate. Do not change ownership or remove unexpected files to pass checks.

For an ordinary Watchtower rollout, confirm the manifest marker matches
the final revision after the ABB read checks. A successful deployment alone
does not establish that a conditional probe, routing diagnostic or timer
actually ran. Record those observations separately when authorized.

The hosted supervisor fixture checks the staged release under both root
and the unprivileged runner UID in a network namespace without external
access. It exercises the real launcher with disposable service and CLI
modules, a real contract import and a deliberate missing probe dependency.
It compares the file set, digests and original manifest after every call.
This covers interpreter behavior. It cannot establish that any particular
conditional production probe ran or identify a historical bytecode writer.

## Independent fleet LCD release check on 001

After local backend success, the 001 job runs
`/usr/bin/python3 -I -B scripts/check-fleet-lcd-release.py` from the
admitted checkout. The same read-only command works as the installation
user from a verified checkout. Compare the JSON with that checkout's SHA.
It queries the user manager twice with a three-second timeout per unit.
It never starts a probe, reloads systemd or changes files.

- `aligned` means matching service and timer files, expected fragments,
  no reported drop-ins or pending reload, matching service command and
  active timer. Confirm a natural cycle and release integrity separately.
- `absent` means both files and both manager units are missing. The
  backend installer does not enroll this optional application.
- `review` exits nonzero and produces a workflow warning. Compare the
  reported disk and manager states independently. Preserve overrides and
  unknown files. The command comparison remains visible even when a
  drop-in is present. A matching command alone cannot attest the rest
  of an overridden service. If the disk matches but the command differs, check for a
  stale loaded definition. Seek separate authorization for a scoped unit
  update or user manager reload. Recheck the report, the next natural timer
  result and the immutable manifest. Do not replay the backend deployment.

A warning leaves backend health and rollback decisions unchanged. There is
no raw unit content or manager output in the report.

## Compatible Watchtower handoff evidence

On a normal forward transition the stager emits the previous and target
revisions only after verifying the selected runtime, checking the owner
and auxiliary membership, and archiving the completed transaction. The
playbook checks both revisions and binds its message to the supervisor
attempt. After reacquiring the deployment lock and checking the pointer
and clear journal, the wrapper looks for that exact message for up to
five seconds. Only a fixed result reaches the deployment log.

- `watchtower_compatible_archived=<target SHA>` identifies a supervised
  forward finish on the compatible path. The stager queries ownership
  without issuing freeze or thaw. Check both pinned compatibility epochs
  and the final manifest, revision and joint verification separately.
- `watchtower_compatible_archived=unobserved` is inconclusive. A different
  callback format, missing journal access, a same-revision deployment or
  recovery can all leave this marker unavailable. Inspect the existing
  run and receipts. Never replay a deployment to obtain this marker.

This diagnostic cannot prove that historical application receipts remained
unchanged or that no independent process modified a ledger. Keep those
checks separate. Never publish private journal lines or transaction tokens.

## Prepared admission recovery coverage

The disposable #1031 suite exercises the existing supervised maintenance
path with one request ledger and two auxiliary SQLite ledgers. It interrupts
each of three acquisitions and three releases after the transaction commits,
then reopens the databases and reconciles the original journal. It also
checks a retained reservation before preflight, a reservation arriving
between acquisitions and a competing owner. A retained reservation must
survive recovery. A foreign owner must leave the journal and fences intact.

Run `python3 -m unittest discover -s tests/deployment -p test_prepared_recovery_1031.py`.
This suite substitutes process and HTTP health checks and the helper launch.
It tests durable state after lost acknowledgements, without a service restart,
privileged account, production database or real request dispatch. It does
not establish the cause of the historical outage. Never clear a reservation
or replay an uncertain deployment to reproduce the fixture.

## Auxiliary admission inspection

On maintenance paths that include auxiliary ledgers, `owner` and `status`
open an existing SQLite database with `mode=ro` and a deferred read
transaction. Each call sees one committed snapshot per database. A freshly
seeded database can lack the optional quota and transition structures.
An incomplete transition schema, unexpected membership or foreign token
requires review. Inspection never installs triggers or repairs the database.

Readiness is advisory. A reservation may commit after inspection. The
existing freeze and thaw transactions still check ownership and active
reservations under the writer lock. Never infer permission to thaw from a
read or clear a retained claim. Ordinary compatible updates use primary-only
ownership checks and do not exercise this auxiliary path.

## Explicit gway-001 maintenance

The optional `deploy-gway-001-only` mode of `deploy-backend.yml` requires
separate operator approval for the current protected main SHA and this
destination. The default remains the joint release. No arbitrary runner,
revision override, provider migration or recovery action is supported.

### Reviewed transition

| Component | Before | After |
| --- | --- | --- |
| Watchtower | `8463712ebeb3b2ba366a5848fe2164755944c505` | same |
| 001 | `7e0ef9061aa9aca37d0c7a3177ee8d05d96fd8f3` | admitted main with runtime matching `0d22c978100e36ef3deaf554f2912932a2fc16f1` |

These are comparison points only. The failed sequential deployment in
run 52369529657 left divergent releases. Inspection 52373709896 is historical
evidence only. Relative to the **installed controller**, the new runtime
changes mobile Liturgia, Android release receipts and quality planning/status.
MCP wire, authentication and routing modules on 001 are unchanged from its
installed baseline. Gateway code differs between these releases. Installing
001 alone does not make new gateway capabilities available. Changes outside
the reviewed orchestration files, docs and tests require compatibility review.

### Evidence required before installation

With separate inspection authorization, use the existing `inspect` mode at
the exact intended main SHA. The read-only inspector checks both running
processes, HTTP and release digest stability. A successful inspection with a
different pointer, an unverified runtime or a pending journal does not earn
the witness step. A normal recovery inspection remains usable in those cases.

For separately authorized 001 maintenance, supply that Actions run ID as
`inspection_run`. Hosted admission checks the owner, workflow, first attempt,
branch, SHA, runner labels, job and successful witness step. The 15-minute
window starts at job start and is checked again under the local lock after
preflight. If expired, stop and request fresh inspection. No Watchtower job
runs in the maintenance dispatch. Read-only SSH rechecks gateway services
and pointer before and after local convergence. These checks cannot prove
the same remote process stayed loaded between observations.

The existing operator queue, canary, ancestry, executor gate and transactional
installers remain mandatory. Local checks include authenticated API health,
controller receipt, local MCP revision and authenticated feed. Installer
failures retain executable backup, restart and health checks and the MCP
stager's independent recovery journal. Late verification failure can leave a
partially advanced controller. Stop, inspect receipts and journal and obtain
separate recovery approval. Do not replay or overwrite a pointer. Scoped
success records only 001 acceptance.

### Offline reproduction

Use clean sibling checkouts named `old1350` (gateway SHA above) and
`pairmel` (Melquisedec `ed105b488ee6646a307368ad770091f4cc6b921a`).
Run `python3 -IB tests/deployment/controller_pair_lab.py` in the candidate.
It passes old gateway discovery and serialized requests into the new receiver,
with simulated SSH and provider registration. Six legacy routes use stub
results. Hours use the pinned provider in memory with database and network
reads forbidden. The lab checks scope mismatch, correlation, mobile parity,
Vespers I/II, unavailable dates and disabled content. It does not exercise
physical services or grant permission for a provider migration.

## Selected Watchtower deployment events

The optional Watchtower policy file
`/etc/systemd/journald@gway-mcp-deploy.conf.d/60-retention.conf` opts the
transaction into the named journal. Verify the effective settings and the
namespace probe before authorizing a run. Keep this policy off SD nodes.
The intended root-managed drop-in contains

```ini
[Journal]
Storage=persistent
MaxLevelStore=info
SystemMaxUse=32M
SystemMaxFileSize=4M
SystemKeepFree=4G
RuntimeMaxUse=8M
MaxFileSec=1day
MaxRetentionSec=7day
ForwardToSyslog=no
ForwardToWall=no
```

Before installing helpers, a short operator probe requires the namespace
socket and the wrapper must read its unique marker back from the probe unit.
Failure blocks preparation. The transaction wants and orders itself after
the socket so stopping a socket cannot stop a live runtime transition. It
sends bounded, nonblocking native datagrams to
`/run/systemd/journal.gway-mcp-deploy/socket`. The service discards its
ordinary stdout and stderr in this mode. Avoid setting `LogNamespace=` on
the transaction. That would give child processes a separate mount namespace
and route their own journal traffic to this store. The recovery service
continues to use the default journal. There is no global level change.

Only phase markers, the exact compatible finish witness, reviewed task
labels with fixed failure categories, and a caught failure's attempt,
revision, phase and error category or exit status are sent. A failed task
may have been rescued. Check the final transaction outcome separately.
If sending fails before Ansible publication, the supervisor aborts. Once
Ansible is running, the callback cannot interrupt recovery. Failed sends
produce an error-priority fallback in the default journal. A
`gway_mcp_transport_v1` event identifies lost evidence. A
`gway_mcp_fallback_v1` receipt records a caught failure using only the
attempt, revision, phase and code. Both are best effort if the default
journal is down. Neither contains task output. The wrapper queries both
journals on failure, preserves the transaction exit code and requires a
retained, attempt-specific completion marker before reporting success.
Missing completion evidence after an applied transaction requires inspection.
Do not replay or infer rollback from that diagnostic failure.

The inspection path checks the unit, invocation where available, and
attempt. A dropped packet, abrupt death or missing callback can leave
incomplete evidence. Journal data never authorizes recovery or deployment.

A named journal runs another journald process on demand. Budget for its
resident memory and active file in addition to the disk target. Journal
readers include root and users with journal privileges. Restrict those
memberships. The journal also adds process metadata. Keep credentials
out of command arguments. Review only the filtered inspection output.

Seven days is the configured retention target. Vacuuming removes archived
files. Daily rotation reduces the age of active records but neither age
nor size is an instantaneous hard bound, especially on an idle or powered
off host. Verify actual retention and disk use independently. A strict
seven-day deletion deadline requires separately reviewed scheduled rotation
and vacuum with margin. Do not vacuum the global journal for this purpose.


Proposed Ansibler maintenance rule for separate review only. On Watchtower
with the dedicated policy, schedule a persistent hourly timer with a
bounded delay and monitor missed runs. Rotate the named namespace first
with `journalctl --namespace=gway-mcp-deploy --rotate`. Only after success
vacuum that same namespace with
`journalctl --namespace=gway-mcp-deploy --vacuum-time=6days --vacuum-size=32M`.
Check command support, namespace isolation and oldest retained event on the
target before enabling it. Fail closed on unsupported flags. Never retry
without the namespace qualifier. The one-day margin covers normal scheduling
jitter. An offline host cannot enforce wall-clock deletion. This change
installs no timer and performs no vacuum.

## Gateway writer extensions

An optional gateway write permission is declared once in its reviewed
`deploy/mcp-bearer/gway-mcp-gateway.service.d/NN-name.conf` file. Use
one literal `ReadWritePaths=` entry per line in the service section, rooted
under `/var/lib/`. The activation playbook installs those exact bytes only
on explicit opt-in. Packaging a fragment alone grants no write access.

The writer guard checks the selected immutable release and its manifest,
the installed unit and loaded fragment bytes, their protected hierarchy,
and the complete effective write set. A different drop-in cannot grant an
additional path. Unrelated non-writing drop-ins need no registry. For
restoration of 8463712 only, the same checks use its original flat package
layout. The OAuth link and monitor keep their independent writer policies.

Dedicated supervisor inspection reads a bounded set of native events
and validates the attempt before publishing reviewed task names. A task
failure during rescue is distinct from the final transaction exit.
