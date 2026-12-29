# Android canary pair verification

For #1067, verify Android-origin artifacts separately from Remote-origin artifacts.
Both commands below are read-only with respect to devices and credentials.
They use the existing GitHub CLI session. No Android SDK or USB is needed.

Use the Android PR number, its complete head SHA and the exact first-attempt
owner dispatch on Android main. A PR rehearsal has no downloadable artifact.
Do not supply a Remote run or a stable release. The second command also checks
the local four-file directory against a fresh download.

```sh
python3 -m gway_remote.android_canary_field --pr "$PR" --verify-android-sha "$SHA" --expected-run "$RUN"
python3 -m gway_remote.android_canary_provision --pr "$PR" --sha "$SHA" --run-id "$RUN" --artifact-dir "$PAIR" --verify-android-pair
```

Expect verified_only, the Android repository, matching run, PR and SHA, and
identical hashes for both APKs. Any mismatch stops the handoff. These results
do not authorize installation, reset, enrollment or device tests.

Keep existing Remote workflows for installation, diagnostic PR 644, feed and
Firebase lab use until the corresponding consumers validate the new origin.
Before removing them, record a successful owner-dispatched pair and independently
check package IDs, runner, test target and shared debug certificate. In a separate
authorized field window, compare the installed stable package digest and signer
to the matching public release and compare canary digest, UID and install times
to the lab baseline. Report missing evidence explicitly. Do not reinstall or
reset either app for this comparison.
