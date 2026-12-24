# Android release-channel bridge: acceptance checklist (#1067)

This checklist is evidence for the migration, not authority to publish, install
on a device, rerun an uncertain promotion, or make physical tests a routine gate.
The multinode lab in #1156 is not a dependency. Use the approved 001 lab for the
one-time channel migration only, in a separate authorized window.

## Before any publication

- Run the offline external-candidate and promotion suites. Verify the existing
  protected-main and exact original approval checks, no replacement draft, and
  that a digest failure cannot produce a published receipt. If the existing
  release is already public but the receipt is missing, reconcile its exact ID,
  public tag and bytes instead of creating or publishing it again.
- Independently inspect the public legacy tag and the canonical candidate
  receipt. Inspect the existing approved draft by release and asset IDs; match
  the candidate, version, destination, SHA-256, signing certificate and package.
  Record only non-sensitive evidence. An approved draft does not count as a
  published bridge or permit promotion of a successor on the extracted channel.
- Rehearse on the designated lab device if separately authorized. Start from
  the **actual public legacy version**, not a newer lab install. If the device
  already runs an equal or newer version, stop and arrange an authorized test
  baseline; do not downgrade, uninstall, wipe app data, or touch the canary to
  manufacture a passing rehearsal.

## After separately authorized release steps

1. **Legacy to bridge.** Publish the existing exact bridge through the legacy
   channel. Independently verify the public tag, package, signer, asset digest
   and terminal receipt. On the lab device, use the app's existing updater to
   discover the bridge through the legacy channel and update in place. Record
   the before/after versions and presence of a working authenticated operation,
   a known preference, Firebase delivery/registration and unchanged canary.
   Do not record tokens, notification contents, or private settings values.
2. **Bridge to extracted channel.** With the legacy bridge receipt verified,
   a separately authorized, newer signed candidate may publish via
   `arthexis/gway-android`. From the installed bridge, use the updater to
   discover that release and update in place. Confirm the selected origin and
   exact downloaded digest, signer, higher version, session and preference
   continuity, Firebase behavior, and canary isolation again. A sideload or
   mocked origin test is not evidence of this public-channel handoff.
3. **Consolidate only after both legs pass.** Keep historical releases,
   receipts and legacy discovery available while the remaining migration
   criteria are reviewed. If either leg is unknown or fails, preserve the
   current channel and receipts; use the documented forward-only recovery path.

Report: candidate IDs and versions; source and public origin for each leg;
release/run/receipt references; SHA-256 and signer checks; authentication,
preferences, Firebase and canary pass/fail/not run; unresolved blockers.

## P5 delivery policy

Keep the bridge published. The API 28 in-app updater passed on the Galaxy S8
with the corrected 827 bootstrap and public 828 (#1067). The USB step from
823 to 827 verified continuity only. The original 820 installer failure remains
historical evidence. Never downgrade a device to reconstruct that attempt.

The 826 build stopped before checkout. The 827 publication timed out after
approval and was retired in #1217. Preserve that evidence and never replay it.
A conflicting release, tag or changed receipt blocks subsequent promotions.
The 828 publication and physical test used the transitional mirror.

Through 823, compatibility checks read the original Remote revision and compare
its Android subtree to the extracted app. From 824, all four boundaries
(dispatch, signing, installation and promotion) use the exact reviewed Android
tree and the build inputs pinned in `android_rc_external.DELIVERY_INPUTS`.
Version 824 uses the reader manifest from Android b9fe1a6 via
`DELIVERY_INPUTS_824`. From 825 the manifest includes the optional NFC launch
alias from 19007d4. The two manifest hashes are mutually exclusive.
A normal Kotlin or resource change no longer needs a mirror PR. Changes to
the production manifest, build policy or release manifest generator need an
explicit pin review. The pins check compatibility, not the safety of arbitrary
source code. Protected review of the whole tree, independent artifact checks,
isolated signing and owner approval remain required.

The 823 pre-create exception is spent. Keep its ledger evidence and the
original publication record. An approved candidate without an owned release
must stop for reconciliation. Do not replay an uncertain creation.

Before removing the mirror, verify an independently reviewed app-only change
through the ordinary authorized pipeline, including the exact approved APK,
unchanged signer and a single publication. Never allocate a test version to
perform a policy dry run.
