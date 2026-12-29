# Enrolled receiver maintenance

Use this path for a reviewed incompatible Python receiver transition. The
existing Watchtower execute decision, pin, chosen installation account and
its existing administrative permissions remain authoritative. Same-epoch
updates continue to use [live replacement](quality-receiver-plan.md).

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
thawing. It never guesses the requested pointer. Review unresolved evidence
before any further maintenance. Failed requests deliberately block automatic
successors.

For 004 the observed legacy release had no compatibility marker or gate
helper. The candidate supplies the gate. Test this transition with an
isolated system manager before live acceptance. The historic Watchtower
incident remains a separate no-replay record.
