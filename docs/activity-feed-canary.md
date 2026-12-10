# Activity Feed stage 7 — controlled canary, NOT activated

## Preconditions
- All seven Draft PRs reviewed, stacked changes integrated in a reviewed candidate
  without merging main; pin SHAs. Separate authorization required to install.
- Confirm installed account and actual Watchtower gateway service ownership.
  Use existing installation identity, no new UID, sudo grant, or execute token.
- Create private 0700 state and backup directories on a dedicated quota-backed
  filesystem. 0600 database/credential files. Enforce OS hard quota covering
  DB + WAL + SHM + backups; SQLite page budget alone is not a total quota.
  Suggested separate central volume 512 MiB, producer volume 128 MiB, backup
  volume 512 MiB; confirm headroom and filesystem support before activation.
- Prepare root-owned exact grants, no wildcard; audit via feed-maintenance
  audit-grants. Verify root and delegated token revocation, scope isolation,
  source/node/repository/type mismatch, disabled routes and no bearer in URL.
  Issue only feed-publish to producers, read to mobile. No secrets in logs.

## Hermetic canary before field authorization
1. Temporary SQLite stores and loopback gateway, synthetic CloudEvents, separate
   scoped test credentials; replay, conflict, concurrent writers, expiry,
   invalid input and unavailable receiver. No real business data.
2. Simulate lost response and restart flusher; exactly one receipt, no primary
   operation failure. Fill quota, verify explicit refusal and recovery.
3. Run backup and restore-new to a separate private directory; compare receipts,
   sequence and quick_check. Never replace a running database or restore old
   cursors without resetting clients. Restore can regress sequence and omit
   later dedup receipts: pause producers, reconcile pending events and client
   cache before any authorized switch.
4. Test isolated user provision twice, no changes second time; activate only
   temporary test timer, verify stop and cleanup. No live service changes.
5. APK canary isolated from production, use read-only temporary credentials,
   validate offline expiry, revocation, navigation and no push/sound.
6. Measure DB/WAL/SHM, queue age, retries and dead counts; monitor via local
   status, never emit feed events from maintenance itself. Prune daily in
   bounded batches of <=1000 by receipt age; checkpoint passive; repeat if
   backlog exists, no automatic VACUUM.
7. Rollback: stop test timer and gateway, revoke only test credentials, delete
   only isolated test state; preserve actual queue, backups and production APK.

## Operational limitations
- max_page_count caps database pages; WAL admission guard is conservative, not
  a hard bound under concurrent readers or checkpoint starvation. A real
  dedicated filesystem quota and free-space measurement are mandatory.
- Backup/restore-new never switches an active store. Review snapshot age and
  reconcile before any real recovery. No retention of backup files automatic.
- Stage 6 recovery-card wrapper pinned to inspected executable hash; no card
  has been written or checked. Offline verification does not attest boot.
- No production ingress/proxy routes, grant provisioning, systemd activation,
  physical quota setup, canary install or backup job has been executed.

The central database is created exclusively in a pre-existing private owner directory by `gway-remote feed-maintenance --database PATH init`; repeating it validates the same existing store and never chmods or replaces it. Schedule `prune` daily using the existing authorized account's systemd user manager only after validating its actual identity; the sample inactive units use a private EnvironmentFile at `%h/.config/gway-remote/feed-maintenance.env` containing only the absolute database location. Do not install them on a producer-only node. Producer `feed --status` includes queue age, retry count, next due and physical file sizes; no payload or identity is returned. The backup wrapper is a separate opt-in operator entry point, not a replacement of the root-owned backup utility.

Before activation, run `gway-remote feed-maintenance check-volume --role central --volume /absolute/private/mount` (and repeat for producer and backup). The command rejects ordinary directories, bind mounts on the same device, oversize volumes and less than 16 MiB free. It is read-only and checks a dedicated filesystem budget rather than assuming a project quota. The operator must separately provision the actual bounded mount. No automatic formatting, mount or quota modifications are permitted.

## Isolated Android transport (stage 7 follow-up)

The existing reviewed APK overlay changes the package to com.arthexis.gwayremote.canary.
That package now selects only https://127.0.0.1:18443; the production package
retains its existing URL and platform trust. Missing or invalid private DER
certificate blocks the canary before connection; its TLS trust store accepts
only the provisioned exact leaf and keeps platform hostname verification.
The leaf requires IP SAN 127.0.0.1. No global device CA install, trust-all
manager, redirect, proxy or production fallback. Cache identity includes the
certificate digest. Feed card external/module actions are hidden in canary.
Other modules of the app are NOT field-authorized by this change.

Activation contract (not executed): reviewed node-owned USB consumer must
verify paired artifact, package identity and exact PR SHA; establish a
dedicated reversible USB-only tunnel for port 18443 to the isolated receiver,
fail if port already allocated, provision the public DER leaf and short-lived
read credential via private canary-only app storage (no arguments/logs).
A separate receiver must use independent temporary registry/store, bounded
storage and no production route; never use main deployment recipes or a live
Watchtower credential. Stop/rollback must revoke test credentials, remove
only the owned USB mapping, restore original device settings and stop/remove
only its isolated instance. If approved runner lacks this capability, stop;
do not use arbitrary ADB or bypass the execution boundary.
The previously built artifact 45473139196 is superseded for transport tests.

The proposed node-owned entry point is gway_remote.android_feed_canary.run.
It reuses existing artifact and physical USB validation, opens only the fixed
loopback feed receiver (no MCP/other routes), requires three distinct bounded
volumes, refuses an existing USB port mapping, and stages a synthetic event via
the real outbox and HTTPS. Credentials are isolated, short-lived and revoked;
the private Android seed is consumed by FeedCanaryProvisionTest and deleted.
The server session cleans up its own temporary directories. The installer does
not consent to a canary reset automatically. No new general node execution
recipe is registered: the new field runner must be reviewed and explicitly
approved through the existing node-owned canary mechanism before physical use.
An ordinary CI emulator invocation skips the operator-only enrollment test.

## Reviewed field runner integration

The draft extends the existing manual Android Canary Install workflow with
`run_feed_tests=RUN_ISOLATED_FEED`. Its existing actor, main-only ref,
self-hosted gway-001 and concurrency gates remain. The physical runner executes
reviewed main code, not an arbitrary PR checkout. It requires PR 706,
`canary_reset=no`, `run_compose_tests=no`, an exact source SHA and successful
paired APK artifact with verified checksums. It does not activate while the
workflow remains only in Draft.

The runner uses three pre-existing owner-private, dedicated bounded mounts:
`~/.local/state/gway-remote/feed-canary-volumes/{central,producer,backup}`.
No fallback to root storage, no automatic mount or privilege change. Physical
preflight checks the actual hostname, non-root identity, dedicated volumes,
single authorized USB device, unlocked/awake screen and production package
baseline. An operator may wake the device using the existing authorized
Android control. Unknown state blocks. A successful run verifies the synthetic
HTTPS receipt, the Android read and denial of a bogus bearer, and one Feed
Compose test. The one-time reader is used only in memory, not persisted in
Keystore or the shared cache. An existing seed/certificate blocks handoff;
cleanup checks absence, and tunnel removal checks ownership. The server
revokes credentials even when Android fails. The existing USB stay-awake
guard restores its prior setting.

Rollback is session rollback, not APK downgrade: the isolated canary APK and
test APK remain installed if installation succeeded. No automatic signature
reset or uninstall of either package, no production package change. All
readers become unusable after the temporary registry is revoked and removed.
If physical acceptance is blocked, no alternate general shell/ADB route is
authorized. A separately reviewed runner activation and approved bounded
volumes are prerequisites; do not merge or deploy main simply to run a test.

## Optional isolated FCM lab receiver

The receiver now accepts one injected lab sender and one exact installation
binding. Registration is available only on its existing USB-loopback TLS
listener, uses the temporary reader, and rejects both the temporary writer
and any non-matching device. The producer can append only the
`notification.requested` event type for the synthetic gway-001 source. The
database and registrations are independent from Watchtower's shared Feed and
are removed on exit. A regular Feed canary leaves registration off.

Use the separate Firebase application `com.arthexis.gwayremote.canary`; its
sender must select that restricted Android package explicitly. Do not point
a canary at the public Feed, reuse its identity, or install a production APK.
The existing #706 field runner does not exercise live push. A separate
`push-v1` instrumentation mode uses the temporary reader and binding only in
its test process and checks the exact configured text and visible notification.
It does not claim production WorkManager or cold-process acceptance. The
manual APK workflow has an owner-only, opt-in `firebase_lab` build flag and
reads only the four `GWAY_ANDROID_LAB_FCM_*` client variables. The production
APK never uses those variables. A separate owner-dispatched `RUN_ISOLATED_FCM` install mode invokes it
with a verified marked lab artifact, one network send attempt, private
loopback Feed, and no APK reset. Its sanitized receipt measures publish to
instrumentation completion, not lock-screen latency. The runner requires the
existing dedicated Feed volumes and a pre-provisioned lab-only ADC file,
`~/.config/gway-remote/fcm-lab/adc.json` (0600 in a 0700 directory), with
Cloud Messaging send permission for this project and Google auth support.
It does not create or copy credentials. The live sender is not part of
the hermetic suite; use only a protected, send-only identity for a physical run.
