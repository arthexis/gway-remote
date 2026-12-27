# Activity Feed — Stages 1–2 (#705)

The feed is a quiet activity history, not an LCD/Sound notification mechanism.
Stage 1A provides the isolated library. Stage 1B adds opt-in HTTP routes to
Watchtower's existing loopback bearer gateway. Stage 2 adds the producer CLI and local outbox. No MCP or Android integration
is enabled, and no production configuration is changed.

## Event contract

A restricted CloudEvents 1.0 JSON envelope: specversion, id, source, type, time,
data and optional subject. All other fields are rejected. Data requires title
(160 characters), summary (1024), category and severity (info/success/warning/error).
Optional fields: node, repository, commit, issue, pr, url, correlation_id.
Identifiers are bounded ASCII tokens; source and subject are bounded strings.
Timestamps must include an offset and are normalized to UTC microseconds.
Links are HTTPS without userinfo, query or fragment; UI must treat them as
untrusted and apply its own destination policy. No logs, secrets or customer
details; producers must enforce redaction, not rely on schema validation alone.
Canonical serialized size is capped at 16 KiB. Stage 1B must also bound raw
request size and JSON parsing before calling this library.

## Store semantics

Use a dedicated trusted local path (not user input). SQLite WAL, schema v1,
append-only events, auto-increment receipt sequence, UTC server receipt time,
and unique (verified producer, authorized source, id). The caller must
authenticate the producer and authorize source, node and visibility before
calling the store. This library only checks source equality and does not
perform authentication. Identical normalized replay returns the original
record; changed payload raises EventConflict. Per-operation connections and
immediate write transactions serialize races. No network or alert side effects.

list_after uses ascending receipt sequence, not event time, so delayed events
remain discoverable. Page limit 1–100, optional exact category filter.
Cursors are scoped to the same database and filter; clients must restart sync
on database replacement or filter change. No global visibility policy or
per-user read state yet. Future API must supply authorization and bounded
history paging separately.

Default row ceiling 200,000; insert fails explicitly at capacity, while
duplicates remain idempotent. prune removes at most 1,000 events per call,
using receipt age (default 180 days). Retained cursors are not reused; gaps
are expected. Replay after pruning can create a new sequence because no
tombstone is retained. Future outbox retry horizon must account for this.
No automatic pruning, byte quota, backup or migration scheduling yet.
SQLite may retain freed pages; physical disk limits and checkpoint/maintenance
policy are acceptance work before production. No changes to live configuration.

## Validation

Run python3 -m unittest tests.core.test_activity_feed -v and the repository
test suite. The core CI group automatically includes the new tests.
Stage 1B requires a separate authorization and ingress review.

## Stage 1B: authenticated HTTP (disabled by default)

- GET /api/feed/events: existing gway:read or gway:execute bearer. Defaults to
  latest receipts descending; before=<seq> continues that history. after=<seq>
  selects incremental ascending receipts. Optional category and limit (1–50).
- GET /api/feed/events/<seq>: same read permission, 404 for missing records.
- POST /api/feed/events: gway:feed-publish or existing gway:execute bearer AND a live explicit grant
  for the stable authenticated principal. HTTP 201 insert, 200 replay, 409
  conflict, 403 denial, 413 oversized, 503 unavailable. Body <=16 KiB, strict
  UTF-8 JSON, duplicate keys rejected. No bearer IDs exposed in responses.
- All readers in this initial operator-only deployment see the same non-sensitive
  activity history. No per-user authorization or public sharing yet.
- Fixed root-owned /etc/gway-remote/activity-feed-sources.json uses the existing
  grant snapshot loader with schema 1 and grants keyed by stable principal ID.
  Each grant has exactly enabled, source, nodes, repositories, types. Lists
  are exact matches; null permits absent node/repository, never a wildcard.
  Reload on each publish. No credentials in grants or event bodies.
- Explicit opt-in GWAY_ACTIVITY_FEED_ENABLED=1 and dedicated absolute
  GWAY_ACTIVITY_FEED_DATABASE path; startup validates grants. Existing service
  and reverse proxy configuration remains untouched. No new listener.
  Stage 2 adds an exclusive feed publisher scope; never give producers execute tokens. Production activation needs
  reviewed path ownership, proxy limits, grant lifecycle and disk budget.
- Test via python3 -m unittest tests.core.test_activity_feed tests.core.test_activity_feed_http -v.

## Stage 2: local producer queue and restricted HTTPS

Use the existing Bearer registry with an exclusive operator-issued
gway:feed-publish scope and the same per-principal feed grant. It does not
imply read, execute or LCD/Sound. The existing local console script
scripts/mcp-bearer.py can issue it; never give an execute token to a producer.
No changes to public OAuth discovery, service units, or proxy routing.

Provision each existing installation user with private (0600)
~/.config/gway-remote/feed.json containing exactly endpoint (HTTPS Watchtower
/api/feed/events URL), source (authorized URI), node (default node or null),
token_file (absolute path to a private 0600 scoped credential), and principal
(the 24-hex stable root credential ID, not a secret).
No token in arguments, event, outbox, or logs. No proxy or redirects.
The same command works on Watchtower and other nodes once configured.

gway-remote feed "Backup completed"
gway-remote feed "Deploy completed" --type deployment.completed --repo arthexis/ocpp-reports
gway-remote feed --json event.json
gway-remote feed --status
gway-remote feed --flush

An explicit --id requires --time for immutable producer retries. The standalone
feed wrapper is optional via GWAY_INSTALL_FEED_ALIAS=1 during installation,
not activated by this PR. The reviewed user systemd unit pair under deploy/systemd can invoke --flush
once per minute, or an existing operator-managed job can do so. The files are
not installed or enabled by this PR. No new daemon is needed.
Enqueue never connects to network; producer hooks use publish_best_effort or
ignore/report CLI failure without failing primary work. SQLite lock timeout
150ms per connection, full synchronous WAL, 2048 rows total, reject newest
when full, no silent eviction. Exact payload remains until receipt; repeat
delivery is safe across crash/restart. Single flusher via flock; retry with
5s exponential backoff up to one hour, batch <=20, HTTPS socket timeout 4s.
Bad payload/conflict is dead; auth/network failures retry for up to 30 days.
Dead items count toward capacity and require explicit --purge-dead; delivered
records expire on flush after 30 days. Do not change producer source or
destination while queued without explicit reconciliation. A root credential
rotation requires grant/identity migration; child rotation under the same
root preserves identity. Automatic provisioning/activation, ingress review,
physical disk budget and production activation remain acceptance work.

The user timer is intended for the existing installation account, never a new
service identity. During a separately authorized rollout, install the two
activity-feed units into that account's user unit directory, reload its user
manager, and enable only the timer. Stop/disable it before rollback; preserve
the outbox. Provision config and scoped credentials first. Unit activation
and actual TLS routing have not been field-tested in this Draft.

## Stage 2 acceptance hardening

The outbox binds endpoint, source and stable root principal. Existing unbound
or differently bound queues with pending/dead records fail closed; reconcile
explicitly instead of replaying under another identity. Server verifies the
claimed root against the authenticated principal. Rotate child credentials
under the same root and atomically replace the 0600 token file. Root replacement
requires explicit reconciliation. When full, reclaim only acknowledged
delivered records; never evict pending or dead records. Central dedup is
authoritative. --check-config checks private files and local route binding
without connecting to the network.

## Stage 3: gateway-local MCP and JSON Feed

With Activity Feed enabled, the existing Watchtower catalog advertises
feed__list, feed__get, feed__summary (read) and feed__publish (execute plus
explicit producer grant). Names are reserved even when disabled; no fallback
to node tools. No new provider daemon or SSH credentials.
MCP list is bounded to 10 events per call. Summary counts up to 500 retained
receipts from after cursor with exact category and severity counts for that
scan and has_more. Concurrent arrival/pruning may change results between pages.
GET /api/feed.json is authenticated like other read routes, returning
application/feed+json and JSON Feed 1.1 plain-text items with stable receipt
IDs within this database. Same cursor parameters as the native list;
_gway carries pagination metadata. No bearer in feed URLs or public proxy change.

### Repeatable opt-in provisioning

After deploying the reviewed zipapp and privately provisioning feed.json and
its scoped token, run scripts/provision-activity-feed.py as the existing
installation user. It checks config/binding, atomically installs the
user-local alias and two managed units, refuses unrelated files, and reports
changed_files=0 on repeat. Without --activate it does not touch systemd.
Only a separately authorized --activate enables the timer. Rollback: disable
and stop the user timer, preserve the outbox and private credentials, and
remove only the managed files if required. No production provisioning is
performed by this Draft.

## Stage 4: Android Home

Home renders a quiet Activity Feed below the existing app information.
Android mobile API credentials and Watchtower MCP bearers are distinct:
configure a read-only Watchtower bearer separately in Settings, encrypted
by the existing Android Keystore. No publish authority is requested.
The fixed existing Watchtower HTTPS origin is used without redirect/proxy
fallback; existing API credentials are never forwarded. The route remains
disabled/unpublished until stage 7. A missing route or authorization denial
clears offline state. Local cache is private, no-backup, credential-bound,
expires after 24 hours, max 100 records; no cross-device read sync yet.
Latest receipts are refreshed on entering Home or manually; older pages use
before cursor, filter locally over loaded records, deduplicate by sequence.
Individual read markers persist locally (bounded). Links are restricted to
known HTTPS destinations and local module IDs; no token is sent to links.
No background worker or notification permission added. Instrumented Compose
tests and JVM model tests are included; actual UI acceptance requires emulator
or separately authorized physical canary, not a deployment.

## Stage 5: receipt-based producers

Deploy Broker emits only after correlated ledger transitions: started (reservation
time), activated (successful recipe, not independent health), failed and uncertain.
Terminal timestamp is immutable under repeat status reads. Local GWay Remote
installer also emits actual rollback transitions; rollback events never claim the
failed SHA was restored. Fleet observer publishes only confirmed transitions,
not renewed LCD leases. Watchtower inventory observer uses the existing trusted
snapshot loader and atomically checkpoints its diff in the producer outbox;
baseline silent, repeated snapshots silent, missing WG contact is unknown not down.
Opt in with private 0600 feed-hooks.enabled containing enabled or trusted
GWAY_ACTIVITY_FEED_HOOKS=1. Watchtower inventory additionally requires private
feed-inventory.enabled in the existing feed config directory, and the existing
account must already be allowed to read the trusted inventory. The existing
feed timer performs the bounded observation before flush. No new user or
privileges, no recursive feed events. Hooks are best effort: local failure or
crash between primary receipt and enqueue can lose a notification, not work.
Actual AgentOps lifecycle integration belongs to its owner repository.

AgentOps owner-side implementation: arthexis/gway-agent-ops PR #111. The hook uses the existing local CLI, with a 1.5-second bound, and is independently opt-in. It records admission, terminal process outcomes and explicit release only after durable journals. No remote operation or LCD/Sound dependency. Android cache operations now serialize across Home instances and reject stale credential writes/deletions; expired offline state is removed when refresh fails. Inventory checkpoint is bound to the producer route and rebaselines if identity changes. Terminal broker polling does not emit historical completed receipts again.

## Stage 7 maintenance

The zipapp exposes local operator-only feed-maintenance --database PATH status, prune, backup --destination NEW, restore-new --destination NEW, and audit-grants. Retention is 180 days by receipt time; prune at most 1000 rows per call and passive checkpoint. Page budgets 256 MiB central / 64 MiB outbox; WAL admission budgets 32 / 8 MiB respectively. SQLite page limits are not total disk limits; filesystem quota remains required. Snapshot and restore create private new files only, preserving sequence and payload, never activate a restored database. See docs/activity-feed-canary.md for acceptance and rollback. All activation remains separate.

## Mobile API key reuse (#705)

Production Android uses the saved HTTPS API origin and existing mobile API key.
GET /api/v1/feed/events is an exact read-only Watchtower route. The existing
mobile API on gway-001 authenticates each request via its fixed private
WireGuard health endpoint (legacy key or revocable read/execute device key).
No extra user credential, no stored copy at Watchtower, no redirect or proxy
for credential verification. Invalid keys return 401; unavailable verifier
returns 503. MCP OAuth and producer scopes remain unchanged. No write method
is accepted by this route. Android removes the old feed-specific preference;
cache identity includes the saved endpoint and key, and changes invalidate it.
The USB canary continues to use its isolated TLS endpoint and ephemeral test
credential, with no fallback or use of the mobile key. Central feed activation
and bounded storage/grants remain independent prerequisites: valid mobile
key returns 404 while the receiver is disabled. The normal reviewed Watchtower
deploy installs only the exact mobile GET route using the existing snippet
and Nginx validation/rollback mechanism.

## Production activation (#705)
The reviewed Watchtower deployment provisions a fixed 512 MiB regular-file ext4
filesystem, never a physical block device. Existing backing files are not
formatted; mount and backing identity are verified before changing ownership.
The gateway writes only its private dedicated mount. Missing storage or invalid
grants disable Feed without disabling MCP. A local receiver-ready receipt,
trusted broker transitions, and periodic trusted inventory transitions use the
same process/service identity; no extra bearer crosses this internal boundary.
The timer also prunes retention. External publishers still require console-issued
narrow bearer and root-owned explicit grants; the initial registry is empty.
The exact producer POST route and mobile GET route remain separately authorized.
Rollback removes newly installed gateway activation on failure, preserving the
bounded filesystem and events; no physical media or charging operations.

## Interactive producer provisioning
The Watchtower operator can issue a per-node AgentOps publisher through the
existing pinned node transport. Run on the Watchtower interactive root console:

    gway-remote feed-provision gway-001 --repository arthexis/gway-agent-ops --repository arthexis/gway-remote

The operator confirms the node name. The existing auth owner issues a 90-day
root principal (never distributed) and a child limited to 30 days; only the
child travels over the pinned forced-command stdin. The root-owned grant is
exact for source, node, repos and AgentOps types, plus a real verification event.
The node verifies HTTPS receipt before atomic config switch. Same-policy child
rotation preserves the root and queued event identity. The superseded child is
revoked after success; uncertain new children are revoked on failure. A root
expiry or changed policy requires explicit reconciliation; no automatic grant
expansion or root replacement. This command does not enable other services or
restart charging. The producer timer and AgentOps opt-in are separate steps.
No tokens go to command arguments, CI, MCP, or user-visible receipts.

### Existing mounted Feed volume reservation
A mounted loop image can lose allocated host blocks after trim/discard. The
provisioner distinguishes backing identity from physical allocation and checks
the active loop backing inode, offset, size limit, mount flags and capacity.
If the verified mounted 512 MiB file is underallocated, it may restore its
reservation with non-truncating posix_fallocate, after checking host free space
plus a 256 MiB margin. It never formats, replaces, resizes, unmounts or deletes
an existing image or database. Unsafe metadata, wrong loop identity, an
unmounted underallocated image or insufficient free space still fail closed.

### Local outbox expiration
Pending events expire after seven days from enqueue, becoming dead without
another network attempt. Dead and delivered rows are removed at 30 days from
enqueue during flush or enqueue; operators can still explicitly purge dead rows.
Delivered receipts may also be evicted earlier under capacity pressure. Central
Feed retention and event identity are unchanged. Flush reports expired and purged
counts separately from delivery attempts.

### Explicit receiver denial

A publisher receiving the fixed API response HTTP 403 with JSON
`{"error":"forbidden"}` retains the original immutable event as dead
under the existing 30-day-from-creation retention policy. It does not
automatically retry a confirmed policy denial or widen a grant. HTTP 401,
unrecognized 403 responses, unavailable transport and server errors retain
bounded retry behavior. An operator must investigate authorization before
any separately reviewed replay; the queue is not automatically purged on
denial. Routine daily health reports are not implicitly authorized.

The existing GitHub Health monitor is the only CI episode source. Its
publisher derives the node from the configured /nodes/<node> source and
never from GitHub metadata. Do not enable the hook until an operator
verifies the existing principal's exact node, repository and CI-event
grants. Do not add unrelated repositories to an AgentOps grant merely
to activate CI, because the current grant lists form a cross-product.
No historical replay or synthetic production CI event is required.

### Operator-local producer policy audit (#705)

On the existing authorized Watchtower console, use the maintenance entry point:

    gway-remote feed-maintenance audit-grants --node gway-001

This reports enabled and disabled policies for the exact node source,
including repository and event-type allowlists, without principal IDs,
credentials or event contents. If multiple policies match, the operator may
select the exact stable root principal already configured on the producer
using `--principal <existing-root-id>`; this is a nonsecret identifier,
not the bearer. A matching policy does not prove an unexpired credential
or successful delivery. Missing or ambiguous policy is not authorization.

This is an operator-local read-only extension, not an MCP or HTTP endpoint.
It does not read the credential database, provision identities, write grants,
enable hooks, send events or perform backups. Default aggregate-only output
is unchanged. Verify producer execution accounts and service opt-ins separately.
OCPP Reports can run under a distinct service account: never copy the
installation user's publisher token or relax private file permissions.

### Optional prompt Android alerts for Aeon MUD

`//watch "You get [item]" --remote "Picked up [item]"` continues to use the
existing publisher. The Android notification displays the configured remote
message after explicit capture expansion (e.g. “Picked up a coin”), not the
raw MUD line. In particular a template without placeholders does not leak
matched text. The message is fetched from the authenticated Feed. Firebase
Cloud Messaging (FCM) carries only a wake type and a revocable-by-rotation
installation nonce, not the title, match, notification message or mobile key.
Polling remains authoritative and uses the same notification cursor/tag, so
a push and a poll do not create two alerts for the same Feed receipt.

This is **off by default**; no credential, Firebase project, protected config
or app publication is provided by the code change. Rollout requirements:

- Configure a Firebase Android app for the production package
  `com.arthexis.gwayremote`; supply the four public app identifiers at APK
  build time (`GWAY_ANDROID_FCM_APP_ID`, `GWAY_ANDROID_FCM_SENDER_ID`,
  `GWAY_ANDROID_FCM_API_KEY`, `GWAY_ANDROID_FCM_PROJECT_ID`) and use the normal
  signed artifact process. Canary and alternate Feed origins stay poll-only.
- On Watchtower, provision a gateway-user-owned mode-0700
  `/var/lib/gwayfeed/mobile-push` on the private Feed volume, and make the
  optional `google-auth[requests]` dependency available to the gateway
  Python in the reviewed host environment. Supply a dedicated FCM sender
  identity via Application Default Credentials, restricted to the Firebase
  project's Cloud Messaging send permission. Do not place sender credentials
  in the APK, repo, CLI output, or logs. Set `GWAY_MOBILE_FCM_PROJECT` and
  `GWAY_MOBILE_FCM_ENABLED=1` only after validating the prerequisites.
- Enable the exact registration location via
  `gway_mobile_push_proxy_enabled=true` in the mobile Feed route playbook.
  Registration requires the existing mobile Feed credential. No command or
  generic notification ingress is opened. Leases expire after 24 hours;
  the app renews them while configured. The relay sends only for recent,
  accepted `MUD watch` notifications from the existing gway-001 publisher.
- To avoid the existing one-minute outbox timer on gway-001, enable the
  best-effort immediate kick with a mode-0600 file
  `~/.config/gway-remote/mud-watch-fast-flush.enabled` containing `enabled`
  for the existing MUD user. It wakes the same user flusher after durable
  enqueue. It does not replace the timer or bypass publisher authorization.
  A concurrent drain or unavailable user systemd can fall back to the timer.

For a Galaxy-only canary, set `GWAY_MOBILE_FCM_CANARY_BINDING` in the
gateway's protected configuration to the verified installation binding (32
lowercase hex digits). Registration refuses other bindings; the dispatcher
also ignores any preexisting registrations for other devices. A malformed or
empty configured value does not enable push. Supply the Firebase app config
only to the signed internal build, not to a public build. The canary gates
FCM only: an event published to the shared Feed is still visible to its
authorized readers. Use an isolated test Feed for synthetic acceptance.

Acceptance: on one signed test phone, with the app backgrounded and screen
locked, use a labeled watch whose configured message differs from the MUD
line. Verify enqueue, Watchtower receipt, pushed wake, and the exact remote
message on the phone; repeat with Wi-Fi off then restored and with push
disabled to verify polling and duplicate suppression. Measure enqueue-to-receipt
separately from receipt-to-visible. FCM and Android scheduling are best effort.
Rollback leaves the Feed and existing watch rules in place: disable the relay
and remove the opt-in registration location and the 001 fast-flush marker.

### Notification-only MCP operator grant (#842)

The gateway verifies execute and resolves the bearer lineage through
`execution_principal` (stable operator mapping when present, otherwise
the verified root). A body source, a node identity and a child key ID
cannot establish that mapping. Public admission flags deliberately omit it.
Only after trusted console verification of the intended principal and
its credential sharing boundary, review the following single entry in the
schema 1 grants map of /etc/gway-remote/activity-feed-sources.json.
Stop if the principal already has a different grant or the source belongs
to someone else. Never overwrite or union unrelated policies.

    {"enabled":true,"source":"/intercal","nodes":[null],"repositories":[null],"types":["notification.requested"]}

This example requires the receiver category check in this change.
Omit node and repository. Use category notification. Feed read visibility
is unchanged. The grant applies to all credentials resolving to that
principal, across HTTP and MCP. It does not grant LCD, Sound or new bearer
scopes. Validate the complete root-owned snapshot before atomic replacement,
preserve ownership and modes, and revert only this entry to revoke it.
The receiver reloads grants at publication. Node provisioning is unrelated.
