# Box 001 owner handoff for Box #174

Owner scope for 001. There is no privileged
Actions job, self-hosted callback, new sudo rule, listener, timer or Remote
grant. The workflow is a public approval record. A successful hosted run
alone never means that a unit was installed or a backup was made.

## Installation and local acceptance

1. Retain the existing owner-only inactive runtime workflow for the exact
   Box #174 revision 1d0cfdc5654a4280668300c53dbdc4a66a98b65b. Confirm its
   receipt for all 37 files. It must finish before either operation.
2. The same owner-dispatched installation publishes two inactive files
   from Remote main under /opt/gway-box-owner/<full Remote commit>/ with
   root:root mode 0644. Require receiver_files=2 and receiver_revision
   matching that commit. Only the explicit 001 and Box #174 pair is enrolled.
   Additional nodes or releases require review. The existing Ansible
   invocation now includes a second fixed play. Stop if the owner's
   execution policy does not permit it. Never extend general sudo.
   Keep the runner checkout isolated from untrusted writers throughout.
   Reinstall verifies existing bytes and can fill missing files. Upgrades
   use distinct directories. Only current main can accept approvals.
   To revoke future acceptance and reinstall while idle, the root owner
   creates a disabled file in /opt/gway-box-owner. This does not cancel
   work or revoke an existing private authorization.
   Acceptance still requires a clean authenticated root console. The host needs
   public HTTPS read access to GitHub for both repositories. Fail closed
   on missing access, rate limits, any drift or unresolved prior work.
3. The sole local interface, from the authenticated root console, is
   `/usr/bin/python3 -IB /opt/gway-box-owner/<full Remote commit>/box-owner.py <numeric run ID>`.
   It checks this exact Remote main, the authenticated original owner
   dispatch and job, the Box release gate and the installed file set.
   The existing Box publication lock is held shared during acceptance.
   No SSH, workflow token or private data transfer to Actions is needed.

## Two separate decisions

* Dispatch gway-box-owner.yml on main with provision-unit. Within 15 minutes
  of the original dispatch, accept its numeric ID locally. This can create
  only the static gway-box-owner-once.service from #174, using exclusive
  publication and daemon-reload. The owner must first confirm no unrelated
  pending manager configuration. A conflicting unit, drop-in or existing
  authority requires owner inspection. No activation occurs. Check static,
  inactive and exact bytes. A partial publication must be reconciled locally.
* Separately review the full legacy or fleet dispatch under the Box owner's
  [single-use contract](https://github.com/arthexis/gway-box/blob/1d0cfdc5654a4280668300c53dbdc4a66a98b65b/docs/recovery/owner-once-001.md).
  Review the operational policy, remaining window, physical card, all
  namespaces, protected source and unlock USB, service recovery, current
  private components, exclusions and every Kindle archive selector. Never
  treat the receipt for the inactive runtime as evidence of that review.
  Do not replace a live or disabled grant. The owner must reconcile prior
  files first. The 001 approval is only for the enrolled 125069950976-byte
  card on /dev/sdb. No manual-10 resume.
* Dispatch start-once only after this review. The owner manager writes
  /etc/gway-box/owner-once-review.json locally as a protected single-link
  root:root 0600 file, with exactly run_id (decimal string for this fresh
  approval), scope (001-full-system-complete-kindle-archive-only),
  dispatch_sha256, selection_sha256, erase_enrollment_sha256 and valid_until
  (Unix seconds within 24 hours covering the estimate). Never print,
  transmit or check in this private input. Accept that run ID once locally
  within the same 15-minute deadline. The owner process must stay attached
  through completion. No general grant is created.
* A start claim is durably published in the private opportunities directory
  before the temporary authorization and the sole blocking systemctl start.
  Only that exact authorization is removed on confirmed inactive or failed
  closure. On interruption, an uncertain result, pending publication or
  changed authority, inspect the unit, private start claim, native consumed
  and terminal receipts and service/media recovery state. Never retry a
  dispatch or clear a claim automatically. Revoke any outstanding approval
  through the owner after reconciliation. Pending boot is not restore
  verification. No unattended boot test or follow-up backup.
