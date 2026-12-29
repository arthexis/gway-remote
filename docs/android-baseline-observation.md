# Observing a published Android baseline

This owner operation records what is on the single authorized physical USB device now.
An audit does not establish when or how the package was installed. It cannot prove
prior authentication, preserved data or a successful upgrade.

After a separate review and merge, use the existing stable certificate workflow on
the trusted signing revision. Retain its successful first-attempt run ID. The
workflow must have run on gway-001 and its revision must match the target signing
receipt. An expired log blocks adoption. Never rerun an old audit to create history.

From a clean protected Remote main checkout on gway-001 as the coordinator owner,
supply both ledger candidate IDs, the reviewed audit and the expected USB model.
Preview first, then repeat with `--record` only after explicit approval.

```sh
python3 -B -m gway_remote.android_rc_observation \
  --baseline "$PUBLISHED_CANDIDATE_ID" --target "$SIGNED_CANDIDATE_ID" \
  --executor "$MERGE_SHA" --executor-tree "$MERGE_TREE" --reviewed-head "$PR_HEAD" \
  --ci-run "$PR_CI_RUN" --audit-run "$CERTIFICATE_RUN" --audit-revision "$SIGNING_SHA" --model "$USB_MODEL"
```

Both paths verify the published asset, tag, production certificate, signed receipts,
owner audit log and fresh USB evidence under the device lock. The original audit
contains no serial. The new event binds a target-specific digest of the live serial
without printing it. A changed observation cannot overwrite an earlier one.

## Exact installer binding

Approve the exact merge SHA and tree independently before recording. Only a
two-parent merge directly onto the original signing revision is admissible.
Its second parent must have the same tree and successful first-attempt PR CI.
Both complete Git trees are compared. Only this six-file change is allowed.
A rebase, squash, unrelated main movement, missing audit log, changed workflow,
expired artifact or changed current Android main requires stopping for review.

The observation is a separate event, never installation history or a signing
grant. Recording does not start a workflow. It pins the installer allowed for
this one signed candidate, exact published predecessor and physical device.
No new APK, service deployment, new signer or alternate installation path is
involved. Keep the original signing run and signed artifact ID unchanged.

After separate physical authorization, use the existing owner coordinator with
the exact target identity, private ledger and artifact directory, and
`--revision "$MERGE_SHA" --external-install --execute`. The existing main-only
lab workflow checks out that exact merge. It revalidates the signing run and
artifact at the original revision, the reviewed merge, published baseline,
USB binding, authentication and downgrade protections before incremental update.
The new receipt adds the observation digest and both revisions. Reconciliation
uses the same intent. Never replay an uncertain install or relax pinning to
accommodate a changed main. Stop on lock, Play Protect or missing authorization.
