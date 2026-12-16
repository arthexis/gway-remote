# Single signed Android release candidate — #753 (supersedes dual-signing design)

## Verified baseline and constraints
At main 531b8f9598f77afe6bc3fbdabf8b252dbafb0f30, android.yml assembles release on main, uses existing GWAY_APK signing secrets, records signer/digest, creates release, downloads and compares it. The keystore is written before Gradle; separate these trust boundaries. android/app/build.gradle.kts uses com.arthexis.gwayremote, minSdk 26, release non-minified and optional environment-driven distribution signing. Do not set signing env during build. android-canary.yml builds debug PR code with separate package and ephemeral signer; historical evidence in #753 comment 7172312094 reports distinct certs. #749 coordinator currently gates PR acceptance using debug canary and #752 single-dispatch barrier. #718 publication hold remains unchanged. Backend deploy admission currently treats these paths as deployment impact; no merge until exact non-runtime path policy reviewed and CI passes, or explicitly authorized backend deployment. No production changes, reset, publish or AgentOps during design.

## Target architecture
One signed distribution APK per immutable candidate; no separate canary signing key, package overlay, or second distribution build. Test APKs/emulators may exist for premerge CI, but they are never distribution candidates and never get production signing material. Use the existing production certificate (pin public digest from independently verified latest release and installed stable app, never assume it matches). Do not provision another key.

1. Premerge: ordinary unit and integrated CI continue. Compose/emulator is explicitly requested only. Preserve existing physical branch gate until an explicitly reviewed replacement is admitted. If physical acceptance is required before main merge, use a separately protected, reviewed integration ref with exact merge-tree proof and equivalent admission; do not sign arbitrary PR heads. Prefer protected main after CI and protected merge, then gate publication on physical acceptance. Feature flags default off for incomplete modules; authorization remains server-side. Do not weaken rulesets or use admin bypass.
2. Candidate allocation: immutable reviewed commit/tree, monotonic versionCode higher than latest published AND lab installed versions, versionName and tag reserved once via a durable serialized ledger. Do not use independent workflow run counters. Record compatibility/feature manifest and candidate ID; identical resume reuses artifact; no rebuild after accepted digest. Concurrent main work may proceed without reusing candidate version; stale candidate cannot release a different tree; supersede by default if main advances unless protected immutable release-ref policy explicitly approved.
3. Build unsigned release once from reviewed integrated commit with no signing secrets, write access or production credential; use pinned dependencies/actions, no shared writable cache with signer. Verify artifact provenance (workflow/ref/actor/run/status, exact artifact ID, source/tree, hash, package/version, non-debuggable, no test-only flag) in isolated trusted fresh runner. Sign only that immutable artifact in protected main workflow/environment, with existing GWAY_APK secrets scoped to signing step, no checkout/Gradle/PR scripts and least permissions. Restrict environment to protected reviewed refs/authorized approvals; verify existing public cert pin, key identity, package/version, apksigner verification, digest, no secrets in logs/artifacts. Sign once, never upload key. Persist signed APK and manifest privately with retention exceeding acceptance; if bytes expire, invalidate and allocate a fresh candidate, never rebuild under old acceptance.
4. Single physical owner: extend #749 and reuse #752 dispatch barrier. Lease/fencing across install, hermetic and authenticated live checks, manual jobs included. Dedicate gway-001 Android as lab by explicit approval; only one production-ID app can be installed on it. Obtain public installed base APK digest, package/version/signing certificate via reviewed owner-only read-only workflow; distinguish installed stable credential presence from canary (no values read). Compare to pinned release certificate and candidate. If absent or wrong signer, missing live credential or version not increasing, stop; no automatic uninstall, data clear, downgrade, reset, new credential or migration of private data. Existing stable app's own data/Android Keystore should survive normal install -r if signer/package/UID compatible; prove with authenticated read-only smoke and local state before/after. Existing canary remains untouched until separate retirement approval; if credential exists only there, owner must authorize legitimate enrollment of lab stable app separately, never copy tokens. No installation on customer devices or distribution channels. Keep test device from auto-updating candidate unexpectedly using an explicit supported lab policy; no global production updater changes.
5. Install exact signed release APK once. Same installed digest -> verify and no-op. Compare post-install APK digest, version, signer, production-ID package, stable credential presence, backend compatibility. Physical acceptance must exercise actual non-debuggable signed artifact using dedicated UI MCP and read-only authenticated flows, including Liturgia rights and Oportunidades, and test that incomplete features are gated. Existing debug instrumentation cannot be assumed to attach to release; retain hermetic Compose on emulator/legacy isolated test package as distinct evidence, not proof of release acceptance. Never sign instrumentation APK with production key just to make tests pass; no clear app data on lab release. Restore screen state; sanitize receipts.
6. Ledger: durable candidate SHA/tree/version/digest/cert/artifact/run IDs, install evidence, per-module live results, lease/expiry, explicit approval, publication and closure. Resume by reconciling actual state; no uncertain replay. Publication workflow only consumes accepted immutable signed APK (no Gradle, no signing secrets); validate lease/approval, hold #718, source compatibility, exact digest and cert, tag/version ordering. Idempotent tag/asset: if already present verify exact bytes and target, otherwise fail closed on conflict; never overwrite. Download release and compare digest/cert/bytes, then close explicitly accepted linked issues only. No publish until #718 accepted and explicit owner authorization to change hold. Rollback via forward-fix with increasing versionCode and same signer; do not assume downgrade possible or delete data.

## Acceptance gates
- [ ] Independently verify current public release and lab installed stable certificate/package/version; compare with signer pin. Record credential presence without secret values; historical missing canary credential remains unknown unless evidence proves cause.
- [ ] Prove signing key available only to isolated trusted signing step for integrated reviewed commit, no PR/Gradle, no second signing key, no signed untrusted PR, no secret exposure. Negative wrong provenance, wrong certificate, package, version, debug/test flags, expired artifacts.
- [ ] One allocation/build/sign/install/promote per candidate; same SHA256 from signed artifact through physical installed APK and downloaded release. Resume/duplicate dispatch and install idempotent; no rebuild or re-sign for promotion.
- [ ] Two successive physical upgrades preserve existing stable lab credential, local settings and Android Keystore-dependent functions; demonstrate authenticated Liturgia/Oportunidades and rights; legacy canary untouched. Fail closed if absent/incompatible or locked; no reset, downgrade, automatic new credential.
- [ ] Premerge CI, rulesets, coordinator lease and #718 hold preserved; document approved replacement for any legacy PR physical check before changing it. Negative concurrency, stale SHA, expired lease, main advances, interrupted stage, tag conflict; no bypass.
- [ ] Existing production release workflow not invoked during design/migration; no customer device modifications; exact Android-only backend deployment impact classification with mixed/unknown paths fail closed.
- [ ] Publication disabled until approved; then verify downloaded asset digest, cert, tag and source before issue closure. Document staged rollback and separate owner-approved retirement of legacy canary.


## Operator-side preparation (staged, not deployed)
Use a reviewed trusted main checkout and the installation owner's authenticated GitHub CLI. The new `python3 -m gway_remote.android_release_candidate` entrypoint uses a private owner-only persistent SQLite file, not runner temporary storage. Its supported operations are allocate, dispatch built, reconcile built, dispatch signed, reconcile signed, and status. For each command supply the same absolute --ledger path, --sha, --tree and --version before the subcommand. Allocate additionally requires independently verified published and installed version floors; reconcile signed requires --certificate. No install or publish subcommand is enabled. A missing run ID after a reserved dispatch is a reconciliation blocker, not a reason to retry. Review the exact GitHub run and artifact with the owner; do not fabricate evidence or clear the ledger.

Production reference verified from GitHub release android-v0.2.793, target a3ec9811a38c8c999a14614c7d404dee604b10a4:
- downloaded APK SHA256 b64d2e336d9099cd266d678625d7d8bcbed5128f0380b30e1302199b0aed3b6a matches GitHub asset metadata;
- extracted APK v2 certificate SHA256 ead21dc9471b403e1331a87d5a67f1e86a2a52a3ae2a5d40ffd8c468d3afc7ce. Extraction alone does not verify the signature; independently verify the published APK with apksigner before authorizing signing.
- Dispatch the owner-only android-canary-certificate.yml with package=stable and expected_certificate equal to the verified reference, after reviewed integration. It shares the hardware concurrency group and reads only the installed base APK and version; no private files. No raw ADB via node_exec. Require exact package, compatible signer, valid version, and an authenticated baseline before allocation/installation.

## Existing lab configuration — owner decision (2026-11-25)
The owner confirms the phone is already configured. Do not implement enrollment, issue or rotate Mobile API credentials, copy tokens, alter endpoint/settings, or use the canary-only run-as bridge. Verify real behavior through the existing stable app and dedicated Android MCP, without exposing secrets. USB authorized/unlocked is distinct from app API authentication. A prior and fresh stable System/API Health check displayed "Token is required"; this is evidence of an unsuccessful authenticated check, not a reason to change configuration. Record ordinary UI/device checks separately from authenticated module acceptance. If the existing configuration cannot demonstrate authenticated operation, report the failed check and stop that gate; no automatic provisioning or reset. Keep both installed apps intact until separately authorized. Preserve #718 and all existing protection.


## Downloadable candidate artifacts — audit decision (2026-11-25)
Owner approved ordinary signed GitHub Actions artifacts before physical acceptance. The repository is public; authenticated GitHub readers may download the candidate. This is intentionally distinct from stable release publication. The 0.2.794 unsigned artifact (build 45692469642, artifact 15059572077, SHA256 ac5e69a5d8372e9f3635d5b2a101cd896711518b77a6e2948d8b4f149669c42f) passed a bounded 186-file pattern scan with no recognized device tokens, GitHub tokens, PEM private keys or keystore files. Six live anonymous/invalid-credential Mobile API checks returned 401. This is not an exhaustive penetration test. Possession of an APK is not API authorization; premature sideload onto an already authorized phone remains a residual operational risk. No automatic discovery of a candidate via the stable release updater.

Sign once in the protected main-only owner-reviewed environment, using the existing production key, exact source and artifact pins, independent apksigner verification of the published reference, package/version and debug/test flags. Upload only gway-remote.apk and manifest.json; no keystore or credentials. No transport key, CMS or additional encryption is needed. Reconcile the exact signed artifact via the recorded workflow and artifact ID, verify digest and certificate, and atomically persist the bytes in an owner-only directory (--artifact-dir). Never overwrite conflicting bytes. The original candidate source/tree and build identity remain unchanged: an explicitly approved delivery-only signing revision may advance main only if the Android subtree is identical and every changed path is in the narrow delivery-fix allowlist. Keep the publication hold and existing credential configuration intact; no rebuild or stable release during acceptance.


## Stable physical installation
The manual main-only android-release-candidate-install.yml workflow uses the same gway-001-android-canary-install concurrency group as the canary and certificate audit. It verifies owner dispatch, exact reviewed workflow revision, delivery-only ancestry and identical Android subtree, existing signed ledger evidence and successful attempt-one signing run, unexpired exact artifact metadata, the locally persisted APK hash/certificate, authorized physical USB and unlocked display. Default preflight is read-only and emits a sanitized receipt. A visible API Health response with the exact authenticated health JSON is required; refresh the existing app first using the dedicated Android MCP tools. A blank or invalid credential, unknown UI, or truncated tree blocks installation; do not read or change credentials to make it pass. The installer makes one incremental install -r only, no first install, uninstall, clear, downgrade, or reset. It reserves the install intent before touching ADB, verifies installed package/version/digest/certificate and unchanged canary path afterwards, and records installed evidence. A replay of the exact installed artifact is a verification-only no-op; uncertain installation may be reconciled only by matching the actual installed identity, never by retrying blindly. The install receipt is not authenticated module acceptance. Actual release UI health, Oportunidades, and Liturgia must still be verified separately; do not mark accepted or publish solely on the install result. The #718 hold remains unchanged.

## Owner-approved independent physical installation
The owner explicitly authorized the laboratory-only incremental installation despite an unverified pre-existing Mobile API credential. Select the explicit owner-dispatched `install-lab-only` mode; normal preflight/install remains strict. The run title, exact immutable artifact, signer, version, USB, device and shared hardware concurrency gates still apply. Record the actual pre-install authentication result; never turn false into true. Installation evidence leaves authenticated acceptance pending, and cannot authorize publication. No reset, credential changes, rebuild, re-sign, or #718 hold removal. Verify UI separately.

## Reconciliation after the semantic scenario reliability rollout (2026-11-26)

Main 4ef64d81857fc7e4a5411138e3c8d63db25ea7ed includes #759/#763/#764. Candidate 794 is recorded as installed only; the signed bytes remain unchanged. A fresh stable API health observation still reported Token is required. This is not proof of credential loss. Do not reinstall 794, reset the canary, or promote the superseded source. Release 793, #718 hold and strict CI remain in place. Android acceptance is not yet a required check.

Use the existing candidate identity and ledger with the new reconciliation-status --artifact-dir <private directory> subcommand to report recorded stages, local APK digest/certificate agreement, current main, publication hold and blockers. It is a read-only checkpoint, not a live device audit or permission to execute. An installed receipt with an unverified pre-upgrade credential cannot establish credential preservation retrospectively. A fresh candidate built at protected main may use the exact same source/workflow revision for installation; the tree must match and any moved main fails closed.

Next: privately restore or verify existing Mobile API access; integrate reviewed #731/#747/#674 changes under their own CI and gates; allocate a fresh monotonic candidate after final integration. Obtain two successive authenticated upgrades and module-level acceptance including rights. #749 must migrate the legacy canary/auto-release coordinator to exact candidate promotion, preserving strict CI and #718. No promotion implementation or acceptance is implied by this checkpoint.

## Automatic authenticated upgrades — staged correction

The stable 0.2.794 app now has a working owner-configured Mobile API baseline (#753 comment 7204848557). For a new reviewed candidate, normal install mode uses the fixed manifest activity and reviewed Home/System/API Health route to make a fresh API request before and after installing exactly the signed APK. It uses the existing Android provider lock throughout the hardware job, bounded fresh UI observations, no secret input or arbitrary destination, and restores initial sleep if safe. Preflight-only and previously authorized exceptional lab-only mode retain their prior semantics.

An immutable upgrade_health record binds the original incremental install run, before and after versions/digests, signer and successful authenticated observations. A failed post-install check does not erase the install receipt or permit reinstall. An already installed digest without an original completed receipt is an uncertain installation, not a new upgrade; reconcile manually, never reconstruct a baseline from a later successful health check. Upgrade-health evidence is not module acceptance or publication approval. #718 remains held; no promotion path is enabled here. The new navigation and receipt code must pass hosted CI and physical validation in the reviewed workflow.

## Reconciled authenticated upgrade chain (2026-11-26)

Exact physical stable APKs 794 -> 795 -> 796 are linked by independently
verified SHA256 identities, the same production certificate, and durable
authenticated before/after receipts. Run 45916104556 recorded successful
installation and authentication before a delayed sleep observation failed;
the later independent audit and #769 reconcile that failure without retrying
installation. Run 45921488776 succeeded, including sleep restoration. The
read-only consecutive_upgrade_health checkpoint reconstructs both receipts
from immutable install/sign records, verifies their shared APK digest,
version, signer, and distinct run IDs, and rejects mismatched or corrupt
receipts. It confers neither module acceptance nor publication authority.
The integrated candidate 796 is bound to source 9d1baf292db18a62438dfc3a8d3c053422a3038e.
Do not advance main with new delivery code until this candidate is reconciled,
or treat an older digest as accepted for a different source. The exact-artifact
publisher and trusted per-module acceptance receipt still require reviewed
implementation; #718 and the signing environment protections remain unchanged.

## Trusted full acceptance and exact-artifact publication (staged in #772)

The main-only hardware workflow has two scopes. Smoke uses the shared USB
concurrency group and device lock to verify the exact signed stable package,
linked authenticated upgrades, live health/Home/feed/Updates, Oportunidades,
quotations, disabled deployment controls and Liturgia readings. It does not
install, copy real customer values, mark real feed items read, dispatch a
deployment, modify credentials or publish. It preserves the canary and restores
the initial sleep state. Smoke alone never authorizes a release.

Full mode independently reconciles owner-dispatched successful exact-main CI,
the candidate's original build and the phone-profile hosted Compose run before
touching the device. The hosted workflow produces a sanitized contract receipt
only after every required named JUnit case actually passes; missing, skipped,
duplicate and failed cases are rejected. Detailed synthetic module tests cover
Oportunidades refresh/stale/consent/pagination/copy/missing credentials,
Liturgia date/form/reader/comparison/search/pagination/rights/library/errors,
quotation refresh/PDF save contract, feed failure and read handling,
navigation, canary isolation and deployment confirmation. Liturgia test data
uses isolated fixture preferences, never the existing library. The full receipt
explicitly separates physical observations from synthetic hosted evidence.
It binds the APK digest, signer, source tree, version and run identities.
Promotion independently re-fetches the hosted artifact and validates the entire
receipt. These are not claims that synthetic error injections ran on production.

The staged publisher defaults to PLAN_ONLY. Explicit owner dispatch with
PUBLISH_EXACT_ACCEPTED_APK requires full acceptance, exact digest, original
signed bytes and verified main/hold policy. It reserves immutable approval,
creates a draft, checks the downloaded bytes, publishes the exact APK, and
verifies the final tag, release notes, APK digest and releases/latest endpoint.
Android-Version-Code metadata is mandatory for AppUpdater compatibility.
Conflicting or uncertain prior publication intent fails closed. An existing
exact published release is verification-only replay. Legacy rebuild publication
is retired in the draft. No signing key is available to promotion.

The #718 marker remains. After full acceptance and separate owner authorization,
only a single reviewed literal hold-marker removal may bridge the accepted source
to the publication revision; unrelated changes supersede a candidate.
796 remains valid historical authentication evidence but is superseded by
concurrent ABB development. Finish CI and the acceptance/promotion pipeline
before allocating one successor. The new tests and workflow have not yet been
physically validated. Do not reinstall 796 or close release-tracked issues
before authorized publication and verification.


### Compatible backend revisions

A signed candidate retains its original full source SHA/tree and artifact identity. A later reviewed main with an unchanged Android subtree and unchanged build workflow may use the existing strict install and full acceptance workflows with the original CI/Compose/build evidence plus `revision_ci_run` (successful owner-dispatched CI at current main) and `backend_run` (successful main backend deployment including actual gway-001 and Watchtower convergence and authenticated checks). Only reviewed non-runtime delivery/evidence changes may follow the deployed revision. The full receipt records the compatibility revision and evidence, and promotion remains separately authorized and bound to that accepted revision (or its exact hold-marker removal). Neither backend compatibility nor the receipt authorizes publication. Uncertain ancestry, changed Android/build inputs, failed/skipped deployment, missing CI or main movement fails closed.


### Owner-side resumable coordinator (#749)

Use `python3 -m gway_remote.android_rc_coordinator --ledger "$HOME/.local/state/gway-android-rc/ledger.sqlite" --artifact-dir "$HOME/.local/state/gway-android-rc/artifacts" --sha SOURCE --tree TREE --version VERSION` to verify an accepted or published historical candidate without writes. For an already allocated candidate, add `--execute --revision REVIEWED_MAIN` on gway-001. The existing owner GitHub CLI session is required. The same ledger stores exact outer workflow requests; a local exclusive lock prevents concurrent coordinators. It reuses original CI and Compose evidence or dispatches only missing exact-main workflows, then existing build/sign/install/full acceptance. It waits up to 3600 seconds per invocation (bounded 0–5400), resumes from durable receipts and never retries a failed or uncertain request automatically. `--ci-run`, `--compose-run`, `--install-run`, `--acceptance-run` adopt explicitly identified existing runs; the normal workflow and receipt validators still apply. A compatible later main requires an already signed candidate, actual `--backend-run` and verified exact current CI (optional `--revision-ci-run`). Main movement stops new operations. Original source evidence must already exist if main moved.

Signing still requires owner authorization of exact environment pins and approval of the protected environment. The coordinator reports required pins (no secrets), dispatches only when they match, and restores the switch to false after the exact terminal signing run if the pins are still its own. It cannot approve the environment. An accepted receipt is recorded only after independent full reconciliation; publication is never dispatched, authorized or implied. If a workflow fails or a dispatch ID is uncertain, stop and inspect existing receipts; do not delete ledger rows or retry mutations. Existing manual acceptance and install runs can be adopted explicitly before starting a coordinator; a tracked failed build/sign/install run needs owner-led reconciliation, not replay. For the read-only full acceptance only, after diagnosing and correcting the cause, explicitly add `--retry-acceptance FAILED_RUN_ID`. The exact terminal failure and absence of any full receipt are independently checked; the failed attempt stays in the ledger, a single child is reserved before dispatch, and resuming the same option cannot create another child. No successful or uncertain acceptance can be retried. If an outer workflow dispatch response was lost, explicitly adopt the independently identified run using its matching run option; a null intent is never automatically replayed. Polling observes only the current active run until it completes, rather than re-downloading earlier evidence every interval. Historical published verification is independent of current main and does not change the app, credentials, release or ledger. Artifacts must still be available for full receipt verification. No new required status checks, automatic merging, scheduled service or credential.

### Recovery of a confirmed pre-install failure

The owner coordinator may accept `--retry-install OLD_RUN` on an independently CI-validated compatible main revision, using the original signed APK and existing backend deployment evidence. This is not a GitHub job rerun. It is permitted only for the tracked first-attempt terminal failure, with exact original candidate identity, failure in the physical prerequisites step, skipped receipt/check steps, no receipt artifact, and **no** physical installation intent (even unbound), installed evidence, or upgrade health receipt. A cancelled, uncertain, post-intent, or successful installation cannot use this path. The prior outer reservation and new specification are retained in `coordinator_install_history`; the new active reservation is committed before dispatch. Reusing the same recovery authorization resumes the active reservation, and an uncertain dispatch requires explicit adoption rather than a replay. The release-status dashboard continues to show the active install key; the archived predecessor remains in the ledger. All original signed artifact, signer, authenticated upgrade, named test, compatibility and full-acceptance requirements remain in force. No publication is performed by the coordinator.

### Fast signed APK for owner review

Use the existing coordinator with `--execute --review-only --revision REVIEWED_MAIN` for an allocated candidate. It checks the exact merged PR tree and successful pre-merge CI, build, signature and immutable artifact, then returns `signed_ready_for_owner_review` with signed artifact/run IDs and hashes. No physical install/acceptance dispatch, no device wake or credential mutation, no accepted or published evidence. The owner can download the signed GitHub Actions artifact and review it directly. Existing protected signing approvals remain required. The full physical path remains available on request. Review mode rejects physical retry/adoption arguments and refuses a candidate with an existing install reservation. The owner-review lane records review_ready independently of installed/accepted. After the owner actually reviews the exact signed artifact, dispatch the existing promotion workflow on the exact source main with confirmation PUBLISH_EXACT_OWNER_REVIEWED_APK, review_sign_run equal to its signed workflow and acceptance_run left at 0. The workflow independently reconciles the hosted evidence and signer and uses the existing exact digest/tag/draft/download checks. A separate explicit owner dispatch is required; review_ready alone does not permit publication. Historical authenticated full acceptance remains valid, and physical diagnostics remain available on request. Never fabricate an installed or accepted receipt.

### Standing review-only signing authorization (proposed policy)

For future exact-main review-only candidates, the coordinator can set the six
candidate pins and enable the existing per-artifact signing switch automatically
after successful pre-merge CI with exact merged tree and immutable build
reconciliation. It verifies protected main, the main-only signing environment,
absence of conflicting signing runs, exact pins and current source. The existing
owner CLI, serialized ledger, isolated signer, reference certificate, artifact
validation, terminal switch reset and uncertain-dispatch reconciliation remain.

The standing owner setting is the nonsecret environment variable
ANDROID_RC_AUTOMATIC_REVIEW_SIGNING=true. Missing or false retains the manual
path. After CI, and only after the previously authorized signing run is terminal
and reconciled, the owner may remove the per-run required-reviewer rule from
android-release-signing while retaining its exact main-only branch policy and
all existing secrets. This trades an independent human key-use gate for reviewed
main, owner dispatch and immutable artifact checks; any workflow admitted to
main that uses this environment is therefore within the signing trust boundary.
Never modify a waiting run's approval policy to unblock it. Disable the standing
variable and restore the reviewer rule to return to manual signing. The
coordinator never modifies protection rules or approves deployments.

Review readiness is not permission to publish. Owner-reviewed exact-APK
promotion remains a separately authorized workflow; no installation or physical
acceptance is dispatched. The legacy full-acceptance coordinator retains its
manual per-artifact pin path.

### Fast owner-review policy — 2026-11-30

The default coordinator execution (including the existing `--review-only`
flag) performs **no post-merge test dispatch**. It requires current protected
main, the strict PR/CI rule, one matching merged PR, equal PR head and main
trees, and successful CI completed before merge. Missing or ambiguous evidence
blocks signing; it never reruns tests to manufacture evidence. The unsigned
build runs assembleRelease only. Existing isolated signing, source/build/hash/
certificate pins, ledger and explicit owner publication approval are unchanged.
The v2 review receipt records pre-merge CI and build evidence, and explicitly
marks emulator and physical acceptance not_run. v1 receipts remain verifiable.

Compose is workflow_dispatch only (phone/narrow/tablet/large-text), not a PR
gate. Existing explicit physical tools remain available. The coordinator's
legacy combined diagnostic/acceptance lane now requires `--full-acceptance`;
only that explicit request may dispatch the legacy hosted/physical checks.
Do not use that lane to generate routine review APKs. No rule or credentials
change, no fabricated acceptance, no automatic publication.


### Compatible owner-review delivery revisions

The immutable candidate source, tree, version and artifact digest never change.
Review-only execution may use a later protected-main revision after proving
source ancestry and an identical Android subtree. Both source and distinct
execution revisions require exact merged-PR/premerge-CI evidence. The build
checks out the immutable source and records its actual delivery workflow SHA;
subsequent signing and promotion preserve that evidence. Between delivery
stages the Android tree, complete .github tree and Android delivery modules
must be identical. Changed Android or delivery policy, incomplete trees,
non-ancestor revisions, mismatched run/manifest, and unresolved dispatches
remain blocking. The physical/legacy lanes are unchanged. No new signing key,
permissions, post-merge test dispatch or automatic publication is introduced.

A compatible main advance during dispatch is admitted only when the actual
Actions head descends from the requested delivery revision and has the same
policy fingerprint. The manifest and ledger retain the actual workflow SHA.
The signer independently checks that fingerprint before using the existing
key. Unknown dispatches are not retried automatically. An explicit
`--recover-build-request REQUEST_ID` first verifies an orphaned executor job,
complete absence of candidate build runs, and the reviewed delivery revision;
it archives the old intent and authorizes one recovery. The next coordinator
invocation consumes that authorization before dispatch; a lost response stays
blocked and must be reconciled, not replayed. No physical path is involved.


### Bounded owner continuation and timing

For an already allocated candidate, dispatch the protected main-only
`android-release-candidate-coordinate.yml` workflow with source SHA, source
tree and version, using `PREPARE_SIGNED_APK`. Its default `PLAN_ONLY` is
read-only. It uses the existing gway-001 Actions runner (installation owner),
the existing authenticated owner CLI session, and the same private ledger
and exclusive lock. No independent service, new credential, key, permissions,
candidate allocation, physical test, or publication is introduced. The
coordinator has a 420-second wait budget and the workflow a ten-minute hard
limit; it polls only the recorded run every five seconds. Unknown dispatches,
failed runs and signing approvals remain blockers, never retries. A repeat
explicit owner invocation reconciles existing evidence. The runner is released
at owner-review readiness, before the existing separately authorized exact
digest promotion workflow is dispatched. The runner must not execute PR code
with the owner CLI session; the continuation workflow admits only owner
dispatch, first attempt, protected main checkout and fixed candidate inputs.

Immutable exact-SHA Git object reads are cached within the process. Premerge
CI proofs are reused only inside one reconciliation tick; mutable main,
environment/pin, release, run state, dispatch listing and protection checks
remain fresh. Promotion starts a new independent evidence scope. The ledger
records bounded sanitized timing events with wall-clock start, monotonic
duration, gate call count/cache hits and outcome, and release-status reports
the latest candidate timings. These are wrapper call counts, not raw HTTP
request counts; nested stage times overlap. Timing failure never grants
authority or authorizes replay. No live throughput measurement is claimed
until a real next candidate traverses the optimized path.

The continuation workflow fails explicitly when its wait budget expires or
an operator approval is still needed; a green run is not merely a queued
APK. A compatible main race may be re-read at most three times, only when
the delivery fingerprint is unchanged and there is no unresolved build or
sign dispatch. Environment pin reads are batched from a complete fresh
listing; writes remain separate, the signing switch remains closed until
all pins and protected main are reverified, and foreign grants are never
retired. No publication occurs from the continuation workflow.

### Phase two: independent parallel reads and exact release identities

Bounded parallel GET batches run at most four requests concurrently; no mutation,
mutable cross-tick cache or shared worker access to the ledger is introduced.
A terminal run observation is passed within the same reconciliation call and
its identity, attempt, conclusion, jobs and artifact still validated. Owner
promotion hashes/verifies the local certificate once per preflight, with
independent hash checks before upload and for draft/published downloads.
The complete release inventory is still required to establish the version
floor; after identifying the draft, refresh it by exact numeric release ID.

### Optional split owner continuation

`android-release-candidate-coordinate-split.yml` is an experimental alternative
to the existing single-runner workflow. Its owner-only PLAN_ONLY mode is
read-only. PREPARE_SIGNED_APK_SPLIT uses at most three local ticks with
zero remote wait budget; between them, hosted jobs use only the existing
read-only Actions token to observe exact recorded run IDs for at most five
minutes each. The existing coordinator independently reconciles all terminal
results, including failed signing runs, and remains the only source of
mutation authority. No owner credentials are sent to hosted jobs. If a
dispatch, wait, or approval is uncertain, stop and explicitly resume the
same candidate; no automatic redispatch. The existing exclusive local ledger
lock and GitHub concurrency group are retained; explicit promotion remains
a separate workflow. Compare queue times, local runner occupancy and total
elapsed time against the single-job path before making split mode the default.

### Phase-two comparative benchmark (2026-11-30)

Measured on gway-001 using the existing private 806 ledger in read-only mode,
the existing signed/published APK, and a separate in-memory telemetry ledger.
Both runs independently verified the original hosted evidence, certificate,
published tag and downloaded bytes. Baseline #833 merge 2733ea3: 23.109 s,
22 adapter calls, 8 cache hits. Phase-two implementation 053f172: 21.212 s,
22 adapter calls, 8 cache hits (8.2% shorter; one observation per revision,
network variation not controlled). This is historical verification, not
a fresh release or promotion benchmark. The same adapter counts do not mean
identical raw HTTP request count. Regression tests verify that reads execute
with at most four concurrent workers, jobs are tied to exact attempt one,
the owner-promotion release inventory is scanned only for version floor
and initial draft discovery, and local ticks yield instead of polling.
The split workflow is opt-in; its three local ticks may add queue/setup
overhead. A full production elapsed-time comparison requires a future
real candidate. No release was generated for benchmarking.


### Explicit prepare-and-publish mode (#846)

Both owner-only continuation workflows now offer `PREPARE_AND_PUBLISH_APK`.
Select it at the initial dispatch to authorize publication of that exact
allocated source/tree/version upon successful protected build and signing.
The older preparation-only modes and PLAN_ONLY default remain unchanged.
After review readiness, a separate local job validates the owner-dispatched
parent, current reviewed main, immutable signing evidence and publication
hold, reserves the exact promotion intent in the same ledger before calling
the existing promotion workflow, then releases the local runner. A hosted
read-only job observes the exact promotion run and verifies the latest tag
and asset metadata; the promotion workflow itself independently checks the
signed bytes, certificate, draft download and final public download.
No rebuild, re-sign, hardware test, new secret or unattended publication.
Failed or uncertain dispatches remain blocked, never silently redispatched.
A subsequent explicitly authorized invocation reconciles the existing exact
run, or verifies an already published candidate without another mutation.

### Physical acceptance after publication

On protected main, the owner can dispatch
`android-release-candidate-accept.yml` with `scope=published-install` and the
published source SHA, source tree and version. This uses only the owner-reviewed
public candidate and only the already installed stable app on the authorized
USB phone at gway-001. The current latest GitHub release, exact bytes, signer,
same Android source tree and unlocked phone must all agree. It never
first-installs, downgrades, clears app data, changes the canary, or reopens
publication. The already-installed exact APK is a no-op. If an attempted
upgrade cannot be confirmed, the intent prevents a blind retry. On success
the existing published navigation runs and restores the display state.
For a manual installation, `scope=published` remains read-only.

### Publish the exact APK after an owner-reviewed lab test

Use the exact-artifact promotion workflow on protected main with
`PUBLISH_EXACT_OWNER_TESTED_APK`, the candidate source/tree/version and SHA-256,
its original signing workflow ID, and its authenticated lab installation
workflow ID. This is an explicit owner attestation that manual testing of
these exact bytes was reviewed and publication is authorized. Do not use it
to dismiss a known failed test. The preflight verifies the bound install
intent, the authenticated upgrade receipt for this artifact, the original
successful build/sign/install runs, protected CI, and the local digest
and production signing certificate.

This route does not require a prior device upgrade receipt and does not grant
or record automated full acceptance. The release records
`Physical-Acceptance: owner-tested (not automated)` and the original lab
installation run. It never installs, downgrades, rebuilds, or signs anything.
The ordinary owner-only and automated-acceptance routes are unchanged.

## Unsigned release dependency cache

The owner-dispatched unsigned build on protected main may refresh the Gradle
dependency cache on its first attempt. Its Gradle user-home cache includes only
`caches/modules-2`, excluding transient lock and garbage-collection markers.
The existing PR build remains read-only; signing consumes the exact unsigned
artifact, never Gradle or its cache. No extra cache-warming build is scheduled.
A cache hit can still lack a particular dependency or its repository metadata.
Compare Gradle restore size/time and dependency-resolution failures across actual
release builds before attributing savings or declaring rate limits resolved.


### Explicit emulator and exact-CI reuse

The emulator workflow, `Android Compose UI Tests`, is manual only. It is not
started by APK preparation, physical-only smoke, or the release coordinator.
For an explicitly requested full acceptance, dispatch the emulator workflow
yourself on the reviewed revision and pass its phone-profile run ID via
`--full-acceptance --compose-run RUN_ID`. The owner coordinator validates it
before requesting any additional hosted CI and preserves all receipt checks.

Before starting checks, look for a queued, running, or already successful
run for the same workflow, event and exact SHA. Do not reopen a PR or trigger
another run while GitHub is processing the existing one. The owner coordinator
rechecks exact main CI while holding its dispatch reservation; a newly visible
run is adopted rather than duplicated. This does not replace required PR CI,
and a previously failed or uncertain run is not silently replayed.

The normal unsigned build writes Gradle cache-restore state, assemble duration,
and exit status to its run summary, including on a Gradle failure. Compare
with the existing cache restore bytes/timing in job logs; a restored Gradle
home is not proof that every dependency was present. No warm-up or benchmark
workflow runs are needed.

## Repository-bound external unsigned candidates (#1067 P2)

The existing ledger is still the sole version allocator. Legacy Candidate
serialization and SHA-256 identities are unchanged. RepositoryCandidate
schema 2 adds the exact repository name and numeric GitHub ID
(arthexis/gway-android, 1498223820); source SHA, full source tree, package and
version remain immutable. Both formats use the same candidate table and
BEGIN IMMEDIATE version-floor transaction; no second database or counter.
The new CLI origin accepts only the existing private 001 ledger and owner
identity. Allocation and initial dispatch require the external build switch;
do not enable it until the remaining migration gates are accepted.

The existing coordinator's external-build-only mode reserves its original
dispatch_intent before dispatch and reconciles attempt one, exact protected
main and premerge CI, repository ID, workflow path, run identity, complete
artifact listing, exact artifact ID, bounded archive, manifest and byte
digest. An explicit adoption can bind a unique matching run to an existing
uncertain intent; it never dispatches again. No artifact name-only adoption.
Status preserves legacy release and installed evidence, identifies the new
origin and does not query the legacy repository for external run IDs.

This increment ends at unsigned_verified_signer_not_admitted. Schema 2
cannot progress through legacy signing, installation or publication. A
separate reviewed signer change must independently verify the external
artifact and current backend compatibility while retaining the existing
protected environment, key, authorization, version floors and historical
receipts. Legacy unresolved candidates remain to be reconciled; no live
allocation, external-build enablement, sign, install or promotion is part
of this source increment.

### External origin admission in the existing protected signer

The same sign-only workflow accepts an explicit source_repository choice.
Legacy defaults remain unchanged. For external candidates it requires a
separate disabled-by-default ANDROID_RC_EXTERNAL_SIGNING_ENABLED switch
and exact environment pins for repository name/ID, full source tree and
v2 candidate ID, in addition to the original source, backend workflow,
artifact, build run, unsigned digest, version and production certificate
pins. The existing owner-only protected signing environment and key are
unchanged. No additional credential is introduced.

Before secrets are exposed, the workflow loads only the four trusted
verification modules from its exact protected backend revision. It
independently checks the fixed public client repository, protected current
main, premerge CI, successful first-attempt build, complete artifact
listing, exact ID, bounded zip members and canonical manifest/digest.
It rejects signature markers and applies the existing package, version,
debug/test-only and reference-certificate checks. Both source pointers
are checked again before key decoding. The first extraction bridge
requires identical application subtrees to the current backend's audited
Android tree; later independent client changes require a separate reviewed
compatibility policy. The signed artifact retains its origin manifest.

This is source admission only. Neither external build nor external
signing is enabled, the hosted signer's existing token's cross-repository
artifact read has not been exercised, and no signing credential or grant
has been changed. The coordinator still stops at unsigned verification;
external signed-receipt admission and the upgrade/publication bridge
must be integrated before any live sign dispatch. No parallel signing
workflow, allocation, key, publisher or production mutation.

### Signed receipts and upgrade preparation

The existing coordinator now has an explicit external-sign continuation for
an allocated and verified-built v2 candidate. It does not set authorization
variables. The existing protected signer must already have exact origin,
source/tree, candidate, backend revision, unsigned run/artifact/digest,
version and certificate pins plus both enabled switches. A newer allocation,
untracked prior sign run or unresolved dispatch blocks new dispatch.
The existing dispatch_intent reserves before mutation. Reconciliation
verifies the exact successful backend signer run, numeric source and signing
repository IDs, archive ID, byte digest, complete manifest, certificate
and predecessor unsigned evidence before appending an immutable signed
receipt and caching the APK in the existing private artifact directory.
No second signer or allocator. An uncertain sign intent is not replayed.

The upgrade_bridge_plan is a read-only preflight projection. It compares a
fresh independently verified lab observation with the existing immutable
installation receipt, verifies unchanged package and production certificate,
and requires the new signed version to exceed installed and published
versions. It does not confer installation or publication authority.
The first physical upgrade must use the existing authorized gway-001
incremental install mechanism without reset, verify authenticated access
before/after, preserve application data, and retain the old stable update
channel (arthexis/gway-remote) until coordinated cutover. The existing
installation workflow still rejects external candidates: its origin-aware
dispatch, physical receipt, and publication bridge remain pending.

Read-only hosted cross-repository access was verified on 2026-12-15 via
GWay Remote run 49659639879, job 152954406609, at f26a63813eeec879460bdf9bc360c3ccfc51f7f8.
The existing hosted workflow token with contents/actions read downloaded
the exact public Android Compose artifact 16933264054 (run 49655790370)
and verified repository, run, size/digest and archive shape. No signing
environment, secret or new grant was used. The temporary probe is removed
from the delivery branch; its immutable run is retained.

### Origin-aware physical upgrade and transitional updater (#1067 P3)

The same physical lab workflow accepts the fixed extracted source repository.
It uses the existing private ledger, bound USB session and exact signed
backend revision. External candidates cannot use install-lab-only, reset,
alternate devices, downgraded versions or unverified authentication. The
installed predecessor must match its historical signed/install receipt.
The coordinator reserves the outer install request in coordinator_run;
the hardware workflow reserves its inner installed intent before ADB.
Only an in-place install -r is permitted; a missing receipt or uncertain
dispatch is never replayed. The physical receipt retains source repository,
numeric repository ID, signing run and predecessor candidate. The separate
upgrade_health receipt requires fresh authenticated responses before and
after and an unchanged canary path. No health receipt means blocked,
even if the APK was physically installed. Successful upgrade is not
publication or full module acceptance.

The transitional stable updater is mirrored byte-for-byte into both
application trees during extraction. The existing legacy release URL and
package remain; the only additional trusted origin is the fixed public
arthexis/gway-android repository. Until its first stable release, HTTP 404
means no extracted update. Both manifests require exact stable tag/version,
unique uploaded APK, digest and canonical asset URL; the extracted manifest
also requires Source-Repository and Source-Commit. Equal version with
different bytes fails closed. Otherwise the highest newer version wins.
Bounded HTTPS redirects allow only known GitHub asset hosts, and downloaded
APK package, actual increasing version and installed signer must match.
Canary updates remain disabled. No change to stored credentials, Firebase
configuration or application preferences. The legacy stable release must
remain discoverable throughout cutover.

Classification-only reconciliation 49660899656 succeeded for previous
reviewed head 15fb2e0ed2f0103b88e771e90f92eebf49a55a6b; accept job skipped.
Native status was No Android changes at that head. Repeated historical
pull_request_target startup_failure runs had no jobs, no check annotations,
and their root cause remains unverified. The new bridge app changes require
their own native CI; never reuse the old classification as their acceptance.

### Origin-aware promotion during extraction (#1067)

Schema-2 candidates keep their Android source repository and original signing
revision. The canonical owner coordinator previews promotion using
`python -m gway_remote.android_rc_external_promotion`, the existing ledger and
private artifact directory, exact SHA/tree/version/candidate ID/digest,
current protected backend revision and fixed destination. Preview never grants
publication authority. An explicit owner dispatch of the existing promotion
workflow with `APPROVE_EXACT_EXTERNAL_APK` creates an exact read-only approval
run; the legacy writer is skipped. A subsequent canonical owner invocation
with its run ID and `PUBLISH_EXACT_EXTERNAL_APK` revalidates the plan, records
immutable intent, creates a draft, verifies bytes/tag, then publishes.
The existing owner credential is used only by the writer; no new credentials
or cross-repository permissions are introduced.

The first schema-2 release goes to the legacy repository using the trusted
signing commit as tag target and preserving external source metadata. It
requires authenticated incremental upgrade evidence. After that bridge, only
higher-version extracted candidates may use the new destination; the legacy
publisher is closed. Routine extracted candidates do not acquire a recurring
physical gate. Reconcile uncertain creation rather than creating another
draft. Preview, build, signing, install and merge never authorize publication.
