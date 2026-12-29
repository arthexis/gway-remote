# Enrolled receiver maintenance

Use this path for a reviewed incompatible Python receiver transition. The
existing Watchtower execute decision, pin, chosen installation account and
its existing administrative permissions remain authoritative. Same-epoch
updates continue to use [live replacement](quality-receiver-plan.md).

## Source staging and admission

Use the existing Watchtower node_exec authorization and the installation
account's existing noninteractive administrative rights. The ordinary
stage-release.yml stages CLI artifacts only. The root-owned checkout pattern
comes from scripts/satellite-runtime-profile-root.sh. Its profile workflow
has a different node list and must stay out of this operation.

After review, use an unused root-controlled directory under /opt/gway-remote
for the exact release. For example, with REVISION replaced by the approved
40-character main SHA, issue the following through the existing operator
channel. Stop if the destination exists or main has moved.

    sudo -n /usr/bin/git clone --quiet --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git /opt/gway-remote/receiver-REVISION

Verify the exact HEAD, canonical origin, clean status, root ownership,
protected ancestors and independently reviewed file digests before launching
the script. Keep the checkout through verification and recovery. Avoid using
the operator-writable development checkout as privileged code. Derive TARGET
from the canonical Git archive of gway_remote at the approved SHA.

The gateway supplies authenticated execution and durable request routing.
The supervisor needs working current pinning, eligibility, principal and
request correlation. There is no dependency on a particular gateway commit.
When the active revision is unavailable, record it as unknown. Prove the
above behaviors with an existing authenticated read-only request and its
matching terminal result. Keep historic backend recovery separate.

## Field procedure

1. Verify the active gateway, execution eligibility, account, backend
   acceptance and node identity. Resolve any outstanding receiver work by
   its existing ID. Confirm idle charging, stable power, available storage,
   and a quiet maintenance window. Admission can be unavailable during the
   transition. Confirm a system manager and unified cgroup hierarchy.
2. Verify a clean, root-controlled checkout at the exact reviewed SHA with
   canonical HTTPS origin. Use the established owner staging process. Verify
   the launcher, installer and imported source before executing them as root.
   Preserve the previous immutable release. Record CURRENT from the active
   package link and TARGET as the SHA-256 of the committed gway_remote Git
   archive. Require existing noninteractive authority for the fixed launcher.
   If any prerequisite is missing, stop before submit.
3. Choose one fresh 32-character lowercase hexadecimal request ID. From the
   reviewed checkout preview the following invocation, then submit it once
   through node_exec with exactly that ID. Use the real absolute checkout
   path and literal reviewed values.

       sudo -n /usr/bin/python3 -IB /REVIEWED/scripts/receiver-maintenance.py submit REQUEST NODE REVISION TARGET CURRENT

4. Poll node_result with the original ID. A local success records that the
   initiating command returned. It cannot prove delivery to the remote
   client. Losing the acknowledgement never permits a second submission.
   A temporary system unit waits up to 120 seconds for that precise local
   job to succeed and its cgroup to disappear. Then it acquires the normal
   package lock, revalidates identity, archive, active pointer and journals,
   and calls the existing maintenance transaction. That transaction freezes
   admission, drains other jobs and active deployments, checks retained
   profiles, switches atomically, verifies import as the selected account,
   and restores the previous pointer on verification failure.
5. Once admission is available, use an independent read-only observation
   with a fresh observation ID and the original request as the argument.

       sudo -n /usr/bin/python3 -IB /REVIEWED/scripts/receiver-maintenance.py status REQUEST

   Require state verified, the recorded node, revision and target digest,
   and unit_load_state not-found after collection. Verify the active pointer
   and a fresh authenticated terminal result independently. The unit uses
   Restart=no and --collect. The durable root-owned receipt remains in
   /opt/gway-remote/.receiver-maintenance/REQUEST.json.

## Recovery

An accepted, waiting or transition receipt without a live unit, a refused
launch, timeout, inspection_required or a missing response requires inspection.
Do not resubmit, remove a receipt, clear a fence, restart the transient
unit or infer successful rollback. Preserve the original ID, boot evidence
and .executor-update.json. If the ordinary channel is frozen, the existing
independent owner recovery procedure is required. The archive installer's
--recover-executor verifies the selected journal release and gate before
thawing. It never guesses the requested pointer. A retained installer
journal or frozen admission requires that existing recovery procedure first.

After recovery or a failed launch, inspect status. Once the original unit
has been collected, use the same protected checkout and existing authority
to reconcile the original receipt with the currently verified pointer.

    sudo -n /usr/bin/python3 -IB /REVIEWED/scripts/receiver-maintenance.py reconcile REQUEST

Reconciliation acquires the submission, worker and package locks. It checks
the origin is gone, the original job has a known terminal result, admission
is open, journals are clear and the selected package is one of the two bound
releases. It verifies import as the configured account, retains the prior
state and records the observed package with outcome unconfirmed. It launches
nothing. Repeating the same ID returns the preserved record. A missing or
unknown ledger result, pending journal, or unrelated pointer remains blocked
for investigation. Never delete a receipt to clear that condition.

For 004 the observed legacy release had no compatibility marker or gate
helper. The candidate supplies the gate. Test this transition with an
isolated system manager before live acceptance. The historic Watchtower
incident remains a separate no-replay record.
