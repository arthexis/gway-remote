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
  --audit-run "$CERTIFICATE_RUN" --audit-revision "$SIGNING_SHA" --model "$USB_MODEL"
```

Both paths verify the published asset, tag, production certificate, signed receipts,
owner audit log and fresh USB evidence under the device lock. The original audit
contains no serial. The new event binds a target-specific digest of the live serial
without printing it. A changed observation cannot overwrite an earlier one.

The new table is separate from release stages. No installed event, dispatch intent,
health claim or promotion is created. This command never changes the installer.
The current installer still requires a historical installed receipt and matching
signing revision. Consuming an observation requires separate delivery review,
fresh device binding and authenticated checks. Do not substitute a newer workflow
SHA for the signing SHA or rebuild a signed candidate to hide this mismatch.
